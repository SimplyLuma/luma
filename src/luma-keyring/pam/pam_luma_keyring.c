// SPDX-License-Identifier: MPL-2.0
/*
 * pam_luma_keyring: keeps the keyring key of an automatic sign-in in step
 * with the account password.
 *
 *     -password optional pam_luma_keyring.so
 *
 * placed in the passwd stack after the modules that set the password. In
 * the update phase it hands the new password to `luma-keyring --pam-rewrap`
 * on a socket, and only when the password change really happened:
 *
 * - It reads PAM_AUTHTOK with pam_get_item and never starts a conversation,
 *   so it cannot add a prompt. No token (a module before it failed and
 *   cleared it) is PAM_IGNORE.
 * - Optional lines still run after a failing substack, so a token alone
 *   proves nothing. The new password must verify against the account's own
 *   hash in /etc/shadow (crypt(3), libxcrypt) before anything is written.
 * - Accounts without a sealed keyring key are left alone without starting
 *   anything.
 *
 * It returns PAM_IGNORE: it can never fail, or succeed, a password
 * change. The helper is bounded in time and is killed past the bound.
 *
 *     -auth    optional pam_luma_keyring.so
 *     -session optional pam_luma_keyring.so
 *
 * placed in gdm-password after pam_gnome_keyring's lines. A password
 * sign-in hands the password to `luma-keyring --pam-login`, which keeps the
 * login keyring in step with how the account signs in, as pam_gnome_keyring
 * keeps it in step with the password: on an account that still has a sealed
 * keyring key but no longer signs in automatically, the keyring moves onto
 * the password and the key's slots are removed; on an account that signs in
 * automatically (gdm's custom.conf), the keyring goes onto a sealed key and
 * its recovery copy onto this password. libpam clears PAM_AUTHTOK when
 * pam_authenticate returns, so the auth line keeps a copy for the session
 * line, as pam_gnome_keyring does: only for those accounts, only once it
 * verified, in PAM's own data, wiped when the session line has used it or
 * the handle ends. The same rules hold: no conversation, the password must
 * verify against /etc/shadow (through unix_chkpwd, as pam_unix does, where
 * SELinux keeps gdm-session-worker from reading the file), nothing runs for
 * other accounts, and the result is always PAM_IGNORE, so it can never fail
 * a sign-in or delay it past its bound.
 */

#define _GNU_SOURCE
#include <crypt.h>
#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <shadow.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <syslog.h>
#include <time.h>
#include <unistd.h>

#include <security/pam_ext.h>
#include <security/pam_modules.h>

#ifndef LUMA_KEYRING_HELPER
#define LUMA_KEYRING_HELPER "/usr/libexec/luma-keyring"
#endif

#define STATE_DIR ".local/state/luma-keyring"
#define STASH_NAME "pam_luma_keyring_password"
#define HELPER_TIMEOUT_MS 20000
#define SESSION_TIMEOUT_MS 10000
#define BUFFER_SIZE 16384
#define CHKPWD_TIMEOUT_MS 5000

#ifndef GDM_CONFIG
#define GDM_CONFIG "/etc/gdm/custom.conf"
#endif

#ifndef UNIX_CHKPWD
#define UNIX_CHKPWD "/usr/sbin/unix_chkpwd"
#endif

#ifndef RUNTIME_ROOT
#define RUNTIME_ROOT "/run/user"
#endif
#define UNLOCK_SOCKET "luma-keyring/unlock"
#define UNLOCK_WANTED "luma-keyring/wants-password"
#define KEYRING_FILE ".local/share/keyrings/login.keyring"
#define KEYRING_CONTROL "keyring/control"
#define UNLOCK_TIMEOUT_MS 1000

struct options {
	const char *helper;
	const char *autologin_config;
	const char *runtime_root;
	bool before_keyring;
	bool debug;
};

static void parse_options(pam_handle_t *pamh, int argc, const char **argv, struct options *options)
{
	options->helper = LUMA_KEYRING_HELPER;
	options->autologin_config = GDM_CONFIG;
	options->runtime_root = RUNTIME_ROOT;
	options->before_keyring = false;
	options->debug = false;
	for (int i = 0; i < argc; i++) {
		if (strcmp(argv[i], "debug") == 0)
			options->debug = true;
		else if (strcmp(argv[i], "before_keyring") == 0)
			options->before_keyring = true;
		else if (strncmp(argv[i], "helper=", 7) == 0 && argv[i][7] == '/')
			options->helper = argv[i] + 7;
		else if (strncmp(argv[i], "autologin_config=", 17) == 0 && argv[i][17] == '/')
			options->autologin_config = argv[i] + 17;
		else if (strncmp(argv[i], "runtime_root=", 13) == 0 && argv[i][13] == '/')
			options->runtime_root = argv[i] + 13;
		else
			pam_syslog(pamh, LOG_ERR, "unknown option: %s", argv[i]);
	}
}

/* Whether the account has a sealed keyring key (or a pending one). lstat
 * only: nothing in the account's home is opened as root here. */
static bool has_slots(const struct passwd *account)
{
	static const char *const names[] = { "login.cred", "login.cred.new" };
	char path[BUFFER_SIZE];
	struct stat st;

	for (size_t i = 0; i < sizeof(names) / sizeof(names[0]); i++) {
		int n = snprintf(path, sizeof(path), "%s/" STATE_DIR "/%s", account->pw_dir, names[i]);
		if (n < 0 || (size_t)n >= sizeof(path))
			continue;
		if (lstat(path, &st) == 0 && S_ISREG(st.st_mode) && st.st_uid == account->pw_uid)
			return true;
	}
	return false;
}

/* The kind of file at DIRECTORY/NAME, owned by the account; 0 when there is
 * none (or it is another account's). lstat only: nothing is opened. */
static mode_t account_file(const struct passwd *account, const char *directory, const char *name)
{
	char path[BUFFER_SIZE];
	struct stat st;
	int n = snprintf(path, sizeof(path), "%s/%s", directory, name);

	if (n < 0 || (size_t)n >= sizeof(path) || lstat(path, &st) < 0 || st.st_uid != account->pw_uid)
		return 0;
	return st.st_mode & S_IFMT;
}

/* The account's runtime directory, by its number: XDG_RUNTIME_DIR is not in
 * the PAM environment when a session that is already running is unlocked. */
static bool runtime_directory(const struct options *options, const struct passwd *account,
                              char *path, size_t size)
{
	int n = snprintf(path, size, "%s/%lu", options->runtime_root, (unsigned long)account->pw_uid);

	return n > 0 && (size_t)n < size;
}

static bool lookup_account(pam_handle_t *pamh, struct passwd *account, char *buffer, size_t size)
{
	const void *user = NULL;
	struct passwd *found = NULL;

	return pam_get_item(pamh, PAM_USER, &user) == PAM_SUCCESS && user != NULL &&
	       ((const char *)user)[0] != '\0' &&
	       getpwnam_r(user, account, buffer, size, &found) == 0 && found != NULL;
}

/*
 * Whether pam_gnome_keyring must be kept from what was typed: the account's
 * keyring daemon is running (the session is only being unlocked) and there
 * is no login keyring. The daemon would make one on that password, and it is
 * told before anything says the password is right: a mistyped PIN would lock
 * the saved passwords for good.
 */
static bool would_make_keyring(pam_handle_t *pamh, const struct options *options)
{
	char buffer[BUFFER_SIZE], runtime[BUFFER_SIZE], path[BUFFER_SIZE];
	struct passwd account;
	struct stat st;
	int n;

	if (!lookup_account(pamh, &account, buffer, sizeof(buffer)) ||
	    !runtime_directory(options, &account, runtime, sizeof(runtime)) ||
	    account_file(&account, runtime, KEYRING_CONTROL) != S_IFSOCK)
		return false;
	n = snprintf(path, sizeof(path), "%s/" KEYRING_FILE, account.pw_dir);
	/* Only a file that is certainly not there counts. */
	return n > 0 && (size_t)n < sizeof(path) && lstat(path, &st) < 0 && errno == ENOENT;
}

static bool config_true(const char *value)
{
	return strcasecmp(value, "true") == 0 || strcmp(value, "1") == 0 || strcasecmp(value, "yes") == 0;
}

static char *trimmed(char *text)
{
	char *end;

	while (*text == ' ' || *text == '\t')
		text++;
	end = text + strlen(text);
	while (end > text && (end[-1] == ' ' || end[-1] == '\t' || end[-1] == '\n' || end[-1] == '\r'))
		*--end = '\0';
	return text;
}

/* Whether gdm signs USER in without a password: [daemon] AutomaticLogin or
 * TimedLogin, enabled, in gdm's custom.conf (autounlock.autologin_users). */
static bool signs_in_automatically(const struct options *options, const char *user)
{
	char line[1024], automatic[256] = "", timed[256] = "";
	bool daemon = false, automatic_on = false, timed_on = false;
	FILE *file = fopen(options->autologin_config, "re");

	if (file == NULL)
		return false;
	while (fgets(line, sizeof(line), file) != NULL) {
		char *text = trimmed(line), *equals, *key, *value;

		if (text[0] == '[') {
			daemon = strcmp(text, "[daemon]") == 0;
			continue;
		}
		if (!daemon || text[0] == '#' || text[0] == ';' || (equals = strchr(text, '=')) == NULL)
			continue;
		*equals = '\0';
		key = trimmed(text);
		value = trimmed(equals + 1);
		if (strcmp(key, "AutomaticLoginEnable") == 0)
			automatic_on = config_true(value);
		else if (strcmp(key, "TimedLoginEnable") == 0)
			timed_on = config_true(value);
		else if (strcmp(key, "AutomaticLogin") == 0)
			snprintf(automatic, sizeof(automatic), "%s", value);
		else if (strcmp(key, "TimedLogin") == 0)
			snprintf(timed, sizeof(timed), "%s", value);
	}
	fclose(file);
	return (automatic_on && strcmp(automatic, user) == 0) || (timed_on && strcmp(timed, user) == 0);
}

/* The account's own hash from /etc/shadow; NULL when it cannot be read. */
static char *account_hash(const char *user)
{
	struct spwd entry, *found = NULL;
	char buffer[BUFFER_SIZE];
	char *hash = NULL;

	if (getspnam_r(user, &entry, buffer, sizeof(buffer), &found) == 0 && found != NULL &&
	    found->sp_pwdp != NULL)
		hash = strdup(found->sp_pwdp);
	explicit_bzero(buffer, sizeof(buffer));
	return hash;
}

static bool equal_in_constant_time(const char *a, const char *b)
{
	size_t length_a = strlen(a), length_b = strlen(b);
	size_t length = length_a > length_b ? length_a : length_b;
	unsigned char difference = length_a != length_b;

	for (size_t i = 0; i < length; i++) {
		unsigned char x = i < length_a ? (unsigned char)a[i] : 0;
		unsigned char y = i < length_b ? (unsigned char)b[i] : 0;
		difference |= x ^ y;
	}
	return difference == 0;
}

static long elapsed_ms(const struct timespec *start)
{
	struct timespec now;

	clock_gettime(CLOCK_MONOTONIC, &now);
	return (now.tv_sec - start->tv_sec) * 1000L + (now.tv_nsec - start->tv_nsec) / 1000000L;
}

static int wait_bounded(pid_t child, int *status, long timeout_ms)
{
	struct timespec start, pause = { 0, 20 * 1000000L };

	clock_gettime(CLOCK_MONOTONIC, &start);
	for (;;) {
		pid_t done = waitpid(child, status, WNOHANG);
		if (done == child)
			return 0;
		if (done < 0 && errno != EINTR)
			return -1;
		if (elapsed_ms(&start) >= timeout_ms) {
			kill(child, SIGKILL);
			while (waitpid(child, status, 0) < 0 && errno == EINTR)
				;
			errno = ETIMEDOUT;
			return -1;
		}
		nanosleep(&pause, NULL);
	}
}

/*
 * Whether TOKEN is USER's password, asked of unix_chkpwd: the helper
 * pam_unix itself runs where /etc/shadow cannot be read, as in
 * gdm-session-worker (SELinux xdm_t) at sign-in. 1 yes, 0 no, -1 not asked.
 */
static int checked_by_unix_chkpwd(pam_handle_t *pamh, const char *user, const char *token)
{
	int fds[2], status = 0;
	pid_t child;

	if (access(UNIX_CHKPWD, X_OK) < 0)
		return -1;
	if (pipe2(fds, O_CLOEXEC) < 0)
		return -1;
	child = fork();
	if (child < 0) {
		close(fds[0]);
		close(fds[1]);
		return -1;
	}
	if (child == 0) {
		char *const args[] = { (char *)"unix_chkpwd", (char *)user, (char *)"nonull", NULL };
		char *const environment[] = { NULL };
		sigset_t none;
		int null = open("/dev/null", O_RDWR | O_CLOEXEC);

		sigemptyset(&none);
		sigprocmask(SIG_SETMASK, &none, NULL);
		for (int signal_number = 1; signal_number < NSIG; signal_number++)
			signal(signal_number, SIG_DFL);
		if (null < 0 || dup2(fds[0], STDIN_FILENO) < 0 || dup2(null, STDOUT_FILENO) < 0 ||
		    dup2(null, STDERR_FILENO) < 0)
			_exit(127);
		if (close_range(3, ~0U, 0) < 0) {
			for (int fd = 3; fd < 65536; fd++)
				close(fd);
		}
		execve(UNIX_CHKPWD, args, environment);
		_exit(127);
	}
	close(fds[0]);
	{
		/* As pam_unix sends it: the password and its NUL. */
		size_t length = strlen(token) + 1, sent = 0;
		while (sent < length) {
			ssize_t n = write(fds[1], token + sent, length - sent);
			if (n < 0 && errno == EINTR)
				continue;
			if (n <= 0)
				break;
			sent += (size_t)n;
		}
	}
	close(fds[1]);
	if (wait_bounded(child, &status, CHKPWD_TIMEOUT_MS) < 0) {
		pam_syslog(pamh, LOG_ERR, "unix_chkpwd did not finish: %m");
		return -1;
	}
	if (!WIFEXITED(status) || WEXITSTATUS(status) == 127)
		return -1;
	return WEXITSTATUS(status) == 0;
}

/* Whether the password is the account's password now: its own hash in
 * /etc/shadow, or unix_chkpwd where the caller may not read the file. */
static bool password_is_set(pam_handle_t *pamh, const char *user, const char *token)
{
	char *hash = account_hash(user);
	bool set = false;

	if (hash == NULL) {
		int checked = checked_by_unix_chkpwd(pamh, user, token);
		if (checked < 0)
			pam_syslog(pamh, LOG_NOTICE, "no password hash to check for %s", user);
		return checked == 1;
	}
	/* A locked or empty entry cannot hold the new password. */
	if (hash[0] != '\0' && hash[0] != '!' && hash[0] != '*') {
		struct crypt_data *data = calloc(1, sizeof(*data));
		if (data != NULL) {
			const char *computed = crypt_rn(token, hash, data, sizeof(*data));
			set = computed != NULL && computed[0] != '*' && equal_in_constant_time(computed, hash);
			explicit_bzero(data, sizeof(*data));
			free(data);
		}
	}
	explicit_bzero(hash, strlen(hash));
	free(hash);
	return set;
}

/* What the helper is run for: its argument, PAM_TYPE and time bound. */
struct step {
	const char *argument;
	const char *pam_type;
	long timeout_ms;
	const char *runtime_dir; /* the session's XDG_RUNTIME_DIR, or NULL */
};

static const struct step REWRAP = { "--pam-rewrap", "password", HELPER_TIMEOUT_MS, NULL };

/* Runs the helper with the password on its standard input. True when it
 * exited 0. */
static bool run_helper(pam_handle_t *pamh, const char *user, const char *token,
                       const struct options *options, const struct step *step)
{
	char user_variable[BUFFER_SIZE], type_variable[64], runtime_variable[BUFFER_SIZE],
	     bus_variable[BUFFER_SIZE];
	int pair[2], status = 0;
	pid_t child;

	if (snprintf(user_variable, sizeof(user_variable), "PAM_USER=%s", user) >= (int)sizeof(user_variable) ||
	    snprintf(type_variable, sizeof(type_variable), "PAM_TYPE=%s", step->pam_type) >=
	            (int)sizeof(type_variable))
		return false;
	runtime_variable[0] = bus_variable[0] = '\0';
	if (step->runtime_dir != NULL &&
	    (snprintf(runtime_variable, sizeof(runtime_variable), "XDG_RUNTIME_DIR=%s",
	              step->runtime_dir) >= (int)sizeof(runtime_variable) ||
	     snprintf(bus_variable, sizeof(bus_variable), "DBUS_SESSION_BUS_ADDRESS=unix:path=%s/bus",
	              step->runtime_dir) >= (int)sizeof(bus_variable)))
		return false;
	if (socketpair(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0, pair) < 0) {
		pam_syslog(pamh, LOG_ERR, "socketpair: %m");
		return false;
	}
	child = fork();
	if (child < 0) {
		pam_syslog(pamh, LOG_ERR, "fork: %m");
		close(pair[0]);
		close(pair[1]);
		return false;
	}
	if (child == 0) {
		char *const args[] = { (char *)"luma-keyring", (char *)step->argument, NULL };
		char *const environment[] = { (char *)"PATH=/usr/bin:/usr/sbin", (char *)"LC_ALL=C.UTF-8",
		                              type_variable, user_variable,
		                              runtime_variable[0] ? runtime_variable : NULL,
		                              bus_variable, NULL };
		sigset_t none;
		int null = open("/dev/null", O_RDWR | O_CLOEXEC);

		sigemptyset(&none);
		sigprocmask(SIG_SETMASK, &none, NULL);
		for (int signal_number = 1; signal_number < NSIG; signal_number++)
			signal(signal_number, SIG_DFL);
		if (null < 0 || dup2(pair[1], STDIN_FILENO) < 0 || dup2(null, STDOUT_FILENO) < 0 ||
		    dup2(null, STDERR_FILENO) < 0)
			_exit(127);
		/* Nothing the caller holds open reaches the helper. */
		if (close_range(3, ~0U, 0) < 0) {
			for (int fd = 3; fd < 65536; fd++)
				close(fd);
		}
		/* passwd is set-user-ID root: act as root throughout (the helper
		 * does the account's part as the account). */
		if (geteuid() == 0 && (setresgid(0, 0, 0) < 0 || setresuid(0, 0, 0) < 0))
			_exit(127);
		if (chdir("/") < 0)
			_exit(127);
		execve(options->helper, args, environment);
		_exit(127);
	}
	close(pair[1]);
	{
		size_t length = strlen(token), sent = 0;
		while (sent < length) {
			ssize_t n = send(pair[0], token + sent, length - sent, MSG_NOSIGNAL);
			if (n < 0 && errno == EINTR)
				continue;
			if (n <= 0)
				break;
			sent += (size_t)n;
		}
		shutdown(pair[0], SHUT_WR);
		close(pair[0]);
	}
	if (wait_bounded(child, &status, step->timeout_ms) < 0) {
		pam_syslog(pamh, LOG_ERR, "luma-keyring %s did not finish: %m", step->argument);
		return false;
	}
	return WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

/* The account named by PAM_USER, with sealed keyring slots (or, at a
 * SIGN_IN, one that signs in automatically), if TOKEN is that account's
 * password now (checked when VERIFY; the session line's copy was checked in
 * the auth phase). False (nothing to do) otherwise. Never starts a
 * conversation. */
static bool account_and_password(pam_handle_t *pamh, const struct options *options,
                                 const char *token, bool verify, bool sign_in, struct passwd *account,
                                 char *buffer, size_t size, const char **user_out)
{
	const void *user = NULL;
	struct passwd *found = NULL;

	if (token == NULL || token[0] == '\0') {
		if (options->debug)
			pam_syslog(pamh, LOG_DEBUG, "no password; nothing to do");
		return false;
	}
	if (pam_get_item(pamh, PAM_USER, &user) != PAM_SUCCESS || user == NULL ||
	    ((const char *)user)[0] == '\0')
		return false;
	if (getpwnam_r(user, account, buffer, size, &found) != 0 || found == NULL)
		return false;
	if (!has_slots(account) && !(sign_in && signs_in_automatically(options, user)))
		return false;
	if (verify && !password_is_set(pamh, user, token)) {
		pam_syslog(pamh, LOG_NOTICE, "password of %s does not verify; keyring key left as it is",
		           (const char *)user);
		return false;
	}
	*user_out = user;
	return true;
}

static const char *authtok(pam_handle_t *pamh)
{
	const void *token = NULL;

	if (pam_get_item(pamh, PAM_AUTHTOK, &token) != PAM_SUCCESS)
		return NULL;
	return token;
}

static void wipe_stash(pam_handle_t *pamh, void *data, int status)
{
	(void)pamh;
	(void)status;
	if (data != NULL) {
		explicit_bzero(data, strlen(data));
		free(data);
	}
}

PAM_EXTERN __attribute__((visibility("default"))) int
pam_sm_chauthtok(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	const char *token, *user = NULL;
	struct passwd account;
	char buffer[BUFFER_SIZE];
	struct options options;

	parse_options(pamh, argc, argv, &options);
	if (!(flags & PAM_UPDATE_AUTHTOK))
		return PAM_IGNORE;
	token = authtok(pamh);
	if (!account_and_password(pamh, &options, token, true, false, &account, buffer, sizeof(buffer), &user))
		return PAM_IGNORE;
	if (run_helper(pamh, user, token, &options, &REWRAP)) {
		if (options.debug)
			pam_syslog(pamh, LOG_DEBUG, "recovery copy of %s re-wrapped", user);
	} else {
		pam_syslog(pamh, LOG_WARNING, "recovery copy of %s not re-wrapped; "
		           "the session asks for the new password", user);
	}
	return PAM_IGNORE;
}

/*
 * The auth phase of a sign-in: for an account with slots, keep the password
 * for the session phase once it verifies. It is checked here, not in the
 * session phase: there pam_selinux has already set the session's SELinux
 * context for whatever runs next, and unix_chkpwd cannot start in it.
 */
/*
 * With before_keyring, on a line of its own right before pam_gnome_keyring's
 * (`[success=1 default=ignore]`): PAM_SUCCESS steps over that one line.
 * It lets nobody in: password-auth, before it, has already passed or failed
 * the sign-in, and a later success does not change a failure.
 */
PAM_EXTERN __attribute__((visibility("default"))) int
pam_sm_authenticate(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	const char *token, *user = NULL;
	struct passwd account;
	char buffer[BUFFER_SIZE], *copy;
	struct options options;

	(void)flags;
	parse_options(pamh, argc, argv, &options);
	if (options.before_keyring) {
		if (!would_make_keyring(pamh, &options))
			return PAM_IGNORE;
		pam_syslog(pamh, LOG_INFO, "no login keyring yet: none is made from what was typed");
		return PAM_SUCCESS;
	}
	token = authtok(pamh);
	if (!account_and_password(pamh, &options, token, true, true, &account, buffer, sizeof(buffer), &user))
		return PAM_IGNORE;
	copy = strdup(token);
	if (copy == NULL)
		return PAM_IGNORE;
	if (pam_set_data(pamh, STASH_NAME, copy, wipe_stash) != PAM_SUCCESS)
		wipe_stash(pamh, copy, 0);
	return PAM_IGNORE;
}

/* Hands TOKEN to the account's own session (luma-keyring-unlock.socket) and
 * does not wait for it: an unlock is never slowed by this. */
static bool tell_session(pam_handle_t *pamh, const struct passwd *account, const char *runtime,
                         const char *token)
{
	struct sockaddr_un address = { .sun_family = AF_UNIX };
	struct timeval bound = { UNLOCK_TIMEOUT_MS / 1000, (UNLOCK_TIMEOUT_MS % 1000) * 1000 };
	struct ucred peer;
	socklen_t peer_size = sizeof(peer);
	size_t length = strlen(token) + 1, sent = 0;
	int fd, n = snprintf(address.sun_path, sizeof(address.sun_path), "%s/" UNLOCK_SOCKET, runtime);

	if (n < 0 || (size_t)n >= sizeof(address.sun_path) ||
	    account_file(account, runtime, UNLOCK_SOCKET) != S_IFSOCK)
		return false;
	fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
	if (fd < 0)
		return false;
	if (setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &bound, sizeof(bound)) < 0 ||
	    connect(fd, (const struct sockaddr *)&address, sizeof(address)) < 0 ||
	    getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &peer_size) < 0 ||
	    peer.uid != account->pw_uid) {
		pam_syslog(pamh, LOG_NOTICE, "the session's saved passwords did not answer");
		close(fd);
		return false;
	}
	while (sent < length) {
		ssize_t done = send(fd, token + sent, length - sent, MSG_NOSIGNAL);
		if (done < 0 && errno == EINTR)
			continue;
		if (done <= 0)
			break;
		sent += (size_t)done;
	}
	close(fd);
	return sent == length;
}

/*
 * A running session was unlocked: gdm refreshes the credentials, and only
 * once the password was accepted. No session is opened, so this is where the
 * password reaches the login keyring that waits for one: a keyring still on
 * the password, a seal that stopped opening, a recovery copy to write. The
 * session leaves wants-password in its runtime directory when it does;
 * otherwise nothing is sent. At a sign-in the session phase does the work.
 */
PAM_EXTERN __attribute__((visibility("default"))) int
pam_sm_setcred(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	const void *stashed = NULL;
	struct passwd account;
	char buffer[BUFFER_SIZE], runtime[BUFFER_SIZE];
	struct options options;

	if (!(flags & (PAM_REINITIALIZE_CRED | PAM_REFRESH_CRED)))
		return PAM_IGNORE;
	parse_options(pamh, argc, argv, &options);
	/* Only a password that verified in the auth phase was kept. */
	if (options.before_keyring || pam_get_data(pamh, STASH_NAME, &stashed) != PAM_SUCCESS ||
	    stashed == NULL) {
		if (options.debug)
			pam_syslog(pamh, LOG_DEBUG, "screen unlocked; no password was kept here");
		return PAM_IGNORE;
	}
	if (!lookup_account(pamh, &account, buffer, sizeof(buffer)) ||
	    !runtime_directory(&options, &account, runtime, sizeof(runtime)) ||
	    account_file(&account, runtime, UNLOCK_WANTED) != S_IFREG) {
		if (options.debug)
			pam_syslog(pamh, LOG_DEBUG, "screen unlocked; the session wants no password");
	} else {
		bool told = tell_session(pamh, &account, runtime, stashed);
		if (options.debug)
			pam_syslog(pamh, LOG_DEBUG, "screen unlocked; the session was %stold", told ? "" : "not ");
	}
	pam_set_data(pamh, STASH_NAME, NULL, NULL);
	return PAM_IGNORE;
}

/*
 * A password sign-in: the login keyring follows the password it was given.
 *
 * Runs after pam_gnome_keyring has started the account's keyring daemon and
 * tried the password. The helper re-keys the keyring onto the password over
 * the account's session bus, as the account, and removes the sealed key's
 * slots; a keyring already on the password only loses its stale slots. If
 * nothing opens it, nothing changes and the device seal keeps unlocking it.
 */
PAM_EXTERN __attribute__((visibility("default"))) int
pam_sm_open_session(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	const void *stashed = NULL;
	const char *token, *user = NULL, *runtime_dir;
	struct passwd account;
	char buffer[BUFFER_SIZE];
	struct options options;
	struct step login = { "--pam-login", "open_session", SESSION_TIMEOUT_MS, NULL };
	int result = PAM_IGNORE;

	(void)flags;
	parse_options(pamh, argc, argv, &options);
	/* Only a password that verified in the auth phase was kept. */
	if (pam_get_data(pamh, STASH_NAME, &stashed) != PAM_SUCCESS || stashed == NULL)
		return PAM_IGNORE;
	token = stashed;
	if (!account_and_password(pamh, &options, token, false, true, &account, buffer, sizeof(buffer),
	                          &user))
		goto done;
	/* pam_systemd sets it once the account's user manager (and its bus) is up. */
	runtime_dir = pam_getenv(pamh, "XDG_RUNTIME_DIR");
	if (runtime_dir == NULL || runtime_dir[0] != '/' || strchr(runtime_dir, ';') != NULL ||
	    strchr(runtime_dir, ',') != NULL) {
		pam_syslog(pamh, LOG_NOTICE, "no session runtime directory for %s; keyring left as it is",
		           user);
		goto done;
	}
	login.runtime_dir = runtime_dir;
	if (run_helper(pamh, user, token, &options, &login)) {
		if (options.debug)
			pam_syslog(pamh, LOG_DEBUG, "login keyring of %s follows the password", user);
	} else {
		pam_syslog(pamh, LOG_NOTICE, "login keyring of %s left on its device key", user);
	}
done:
	/* The copy is wiped as soon as it is no longer needed. */
	if (stashed != NULL)
		pam_set_data(pamh, STASH_NAME, NULL, NULL);
	return result;
}

PAM_EXTERN __attribute__((visibility("default"))) int
pam_sm_close_session(pam_handle_t *pamh, int flags, int argc, const char **argv)
{
	(void)pamh;
	(void)flags;
	(void)argc;
	(void)argv;
	return PAM_IGNORE;
}
