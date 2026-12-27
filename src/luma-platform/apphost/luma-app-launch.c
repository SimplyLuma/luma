// SPDX-License-Identifier: Apache-2.0
// The one way into Luma's applications from the operating system image, and a
// native, unprivileged client for the per-user Python/GTK app host.
#define _GNU_SOURCE
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/stat.h>
#include <poll.h>
#include <unistd.h>
#include <fcntl.h>
#include <signal.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <limits.h>
#include <linux/limits.h>
#ifndef LUMA_LAUNCHER_DIR
#define LUMA_LAUNCHER_DIR "/usr/libexec/luma-app-launchers"
#endif
// The applications that this system runs from their signed Flatpaks.
#ifndef LUMA_ROLES
#define LUMA_ROLES "/usr/share/luma/first-party-app-roles.json"
#endif
// Flatpak keeps a link here for each application that is installed for everyone.
#ifndef LUMA_EXPORTS
#define LUMA_EXPORTS "/var/lib/flatpak/exports/bin"
#endif
#ifndef LUMA_FLATPAK
#define LUMA_FLATPAK "/usr/bin/flatpak"
#endif
#ifndef LUMA_PYTHON
#define LUMA_PYTHON "/usr/bin/python3"
#endif
#ifndef LUMA_ROLES_OWNER
#define LUMA_ROLES_OWNER 0
#endif
// Each command of the image that opens an application, by the application.
static const char *const commands[][2] = {
    {"prairie-calendar", "org.projectluma.Calendar"},
    {"prairie-camera", "org.projectluma.Camera"},
    {"prairie-clock", "org.projectluma.Clock"},
    {"prairie-contacts", "org.projectluma.Contacts"},
    {"prairie-messages", "org.projectluma.Messages"},
    {"prairie-notes", "org.projectluma.Notes"},
    {"prairie-phone", "org.projectluma.Phone"},
    {"prairie-photos", "org.projectluma.Photos"},
    {"prairie-tasks", "org.projectluma.Tasks"},
    {"prairie-voice-memos", "org.projectluma.VoiceMemos"},
    {"prairie-weather", "org.projectluma.Weather"},
    {"luma-connect", "org.projectluma.Connect"},
    {"luma-mods", "org.projectluma.Mods"},
    {"luma-viewer", "org.projectluma.Viewer"},
    {"viola-browser", "com.rhyme.viola"},
    {"io.luma.Monitor", "io.luma.Monitor"},
    {"org.projectluma.Charlie", "org.projectluma.Charlie"},
    {"org.projectluma.Leaf", "org.projectluma.Leaf"},
    {"org.projectluma.Tide", "org.projectluma.Tide"},
};
extern char **environ;
static int application_fd = -1;
static void forward(int number) {
    if (application_fd >= 0)
        syscall(SYS_pidfd_send_signal, application_fd, number, NULL, 0);
}
static void quoted(FILE *stream, const char *value) {
    fputc('"', stream);
    for (const unsigned char *p = (const unsigned char *)value; *p; p++) {
        if (*p == '"' || *p == '\\') { fputc('\\', stream); fputc(*p, stream); }
        else if (*p < 32) fprintf(stream, "\\u%04x", *p);
        else fputc(*p, stream);
    }
    fputc('"', stream);
}
static int run_here(const char *program, int count, char **args) {
    char **python = calloc((size_t)count + 4, sizeof(char *));
    if (!python) return 127;
    python[0] = LUMA_PYTHON; python[1] = "-sP"; python[2] = (char *)program;
    for (int i = 0; i < count; i++) python[i + 3] = args[i];
    // The fallback must not attempt a second handoff through the Python shim.
    setenv("LUMA_APP_HOST", "0", 1);
    execv(python[0], python);
    perror(program); free(python); return 127;
}
// The role contract is a small file of the image, written by its composer: an
// application's name is a key in it once, with its role as the value.
static int signed_role(const char *app) {
    char text[65536], key[256]; struct stat info; ssize_t length = 0, part;
    int fd = open(LUMA_ROLES, O_RDONLY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) return 0;  // a development system without signed applications
    if (fstat(fd, &info) < 0 || !S_ISREG(info.st_mode) || info.st_uid != LUMA_ROLES_OWNER || info.st_mode & 022) {
        close(fd); return 0;
    }
    while (length < (ssize_t)sizeof text - 1 && (part = read(fd, text + length, sizeof text - 1 - length)) > 0) length += part;
    close(fd); text[length] = 0;
    snprintf(key, sizeof key, "\"%s\"", app);
    const char *value = strstr(text, key);
    if (!value) return 0;
    value += strlen(key); value += strspn(value, " \t\r\n");
    if (*value++ != ':') return 0;
    value += strspn(value, " \t\r\n");
    return !strncmp(value, "\"signed-system-flatpak\"", strlen("\"signed-system-flatpak\""));
}
// Start the signed application, or say that it is not there. The old copy in
// the image never opens a window: it would have data of its own. Flatpak
// checked the signature when it installed; the Dock starts the same export.
static int run_signed(const char *app, int count, char **args) {
    char link[PATH_MAX]; int service = 0;
    char **run = calloc((size_t)count * 3 + 8, sizeof(char *)); int n = 0;
    if (!run) return 127;
    snprintf(link, sizeof link, "%s/%s", LUMA_EXPORTS, app);
    if (access(link, X_OK) == 0) {
        run[n++] = LUMA_FLATPAK; run[n++] = "run"; run[n++] = "--system"; run[n++] = "--file-forwarding"; run[n++] = (char *)app;
        for (int i = 0; i < count; i++) {
            // A file a person names is passed as the desktop entry passes it.
            int path = args[i][0] != '-' && access(args[i], F_OK) == 0, uri = !strncmp(args[i], "file://", 7);
            if (path || uri) run[n++] = path ? "@@" : "@@u";
            run[n++] = args[i];
            if (path || uri) run[n++] = "@@";
        }
        execv(run[0], run);
        perror(LUMA_FLATPAK);
        n = 0;
    }
    for (int i = 0; i < count; i++) service |= !strcmp(args[i], "--gapplication-service");
    run[n++] = LUMA_PYTHON; run[n++] = "-sP"; run[n++] = "-m"; run[n++] = "luma_installer.missing_app";
    run[n++] = service ? "--service" : "--open"; run[n++] = (char *)app;
    for (int i = 0; i < count; i++) run[n++] = args[i];
    run[n] = NULL;
    execv(run[0], run);
    perror(app); free(run); return 127;
}
int main(int argc, char **argv) {
    const char *base = strrchr(argv[0], '/'); base = base ? base + 1 : argv[0];
    char target[PATH_MAX]; const char *program; int first;
    if (!strcmp(base, "luma-app-launch")) {
        if (argc < 2) { fputs("usage: luma-app-launch PROGRAM [ARGUMENTS]\n", stderr); return 2; }
        program = argv[1]; first = 2;
    } else {
        if (snprintf(target, sizeof target, "%s/%s", LUMA_LAUNCHER_DIR, base) >= (int)sizeof target) return 127;
        program = target; first = 1;
    }
    char absolute[PATH_MAX];
    int agent = 0, sandboxed = access("/.flatpak-info", F_OK) == 0;
    for (int i = first; i < argc; i++) agent |= !strcmp(argv[i], "--agent");
    // Login agents and other work without a window stay with the image.
    if (!agent && !sandboxed) {
        const char *command = strrchr(program, '/'); command = command ? command + 1 : program;
        for (size_t i = 0; i < sizeof commands / sizeof commands[0]; i++)
            if (!strcmp(command, commands[i][0]) && signed_role(commands[i][1]))
                return run_signed(commands[i][1], argc - first, argv + first);
    }
    if (!realpath(program, absolute)) return run_here(program, argc - first, argv + first);
    program = absolute;
    if (agent) return run_here(program, argc - first, argv + first);
    // A sandbox keeps its own interpreter and permissions, even if it happens
    // to expose the session's acceleration socket.
    if (sandboxed) return run_here(program, argc - first, argv + first);
    const char *runtime = getenv("XDG_RUNTIME_DIR"), *disabled = getenv("LUMA_APP_HOST");
    if (!runtime || (disabled && !strcmp(disabled, "0"))) return run_here(program, argc - first, argv + first);
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    if (snprintf(address.sun_path, sizeof address.sun_path, "%s/luma/app-host.sock", runtime) >= (int)sizeof address.sun_path)
        return run_here(program, argc - first, argv + first);
    int connection = socket(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0), cwd = -1;
    if (connection < 0) return run_here(program, argc - first, argv + first);
    // A wedged accelerator must never add seconds to an ordinary launch.
    struct timeval timeout = {.tv_usec = 150000};
    setsockopt(connection, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout);
    setsockopt(connection, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof timeout);
    if (connect(connection, (struct sockaddr *)&address, sizeof address) < 0) goto fallback;
    cwd = open(".", O_PATH | O_DIRECTORY | O_CLOEXEC);
    if (cwd < 0) goto fallback;
    char *json = NULL; size_t length = 0;
    FILE *stream = open_memstream(&json, &length);
    if (!stream) goto fallback;
    fputs("{\"protocol\":2,\"native\":true,\"safe_path\":true,\"python\":\"/usr/bin/python3\",\"argv\":[", stream);
    quoted(stream, program);
    for (int i = first; i < argc; i++) { fputc(',', stream); quoted(stream, argv[i]); }
    fputs("],\"env\":{", stream);
    int entries = 0;
    for (char **item = environ; *item; item++) {
        char *equal = strchr(*item, '=');
        if (!equal) continue;
        if (entries++) fputc(',', stream);
        char *name = strndup(*item, (size_t)(equal - *item));
        if (!name) { fclose(stream); free(json); goto fallback; }
        quoted(stream, name); free(name); fputc(':', stream); quoted(stream, equal + 1);
    }
    fputs("},\"cgroup\":", stream);
    FILE *groups = fopen("/proc/self/cgroup", "re"); char line[PATH_MAX + 8]; int found = 0;
    if (groups) {
        while (fgets(line, sizeof line, groups)) if (!strncmp(line, "0::", 3)) {
            line[strcspn(line, "\n")] = 0; quoted(stream, line + 3); found = 1; break;
        }
        fclose(groups);
    }
    if (!found) fputs("null", stream);
    fputc('}', stream); fclose(stream);
    if (length > (1 << 20)) { free(json); goto fallback; }
    int fds[] = {STDIN_FILENO, STDOUT_FILENO, STDERR_FILENO, cwd};
    union { struct cmsghdr alignment; char data[CMSG_SPACE(sizeof fds)]; } ancillary = {0};
    struct iovec vector = {.iov_base = json, .iov_len = length};
    struct msghdr message = {.msg_iov = &vector, .msg_iovlen = 1, .msg_control = ancillary.data, .msg_controllen = sizeof ancillary.data};
    struct cmsghdr *control = CMSG_FIRSTHDR(&message);
    control->cmsg_level = SOL_SOCKET; control->cmsg_type = SCM_RIGHTS; control->cmsg_len = CMSG_LEN(sizeof fds);
    memcpy(CMSG_DATA(control), fds, sizeof fds);
    ssize_t sent = sendmsg(connection, &message, MSG_NOSIGNAL); free(json);
    if (sent != (ssize_t)length) goto fallback;
    close(cwd); cwd = -1;
    char reply[256] = {0}; vector.iov_base = reply; vector.iov_len = sizeof reply - 1;
    memset(ancillary.data, 0, sizeof ancillary.data); message.msg_controllen = sizeof ancillary.data;
    ssize_t received = recvmsg(connection, &message, MSG_CMSG_CLOEXEC);
    if (received <= 0) goto fallback;
    for (control = CMSG_FIRSTHDR(&message); control; control = CMSG_NXTHDR(&message, control))
        if (control->cmsg_level == SOL_SOCKET && control->cmsg_type == SCM_RIGHTS) {
            size_t n = (control->cmsg_len - CMSG_LEN(0)) / sizeof(int);
            int *passed = (int *)CMSG_DATA(control);
            for (size_t i = 0; i < n; i++) { if (application_fd < 0) application_fd = passed[i]; else close(passed[i]); }
        }
    if (application_fd < 0 || !strstr(reply, "\"pid\"") || (message.msg_flags & (MSG_TRUNC | MSG_CTRUNC))) goto fallback;
    const char commit[] = "{\"start\":true}";
    if (send(connection, commit, sizeof commit - 1, MSG_NOSIGNAL) != sizeof commit - 1) goto fallback;
    const int signals[] = {SIGTERM, SIGINT, SIGHUP, SIGQUIT, SIGUSR1, SIGUSR2};
    struct sigaction action = {.sa_handler = forward}; sigemptyset(&action.sa_mask);
    for (size_t i = 0; i < sizeof signals / sizeof signals[0]; i++) sigaction(signals[i], &action, NULL);
    struct pollfd waiting[] = {{connection, POLLIN, 0}, {application_fd, POLLIN, 0}};
    int running = 1;
    while (1) {
        int ready = poll(waiting, 2, running ? -1 : 1000);
        if (ready < 0 && errno == EINTR) continue;
        if (ready <= 0) break;
        if (waiting[1].revents) { running = 0; waiting[1].fd = -1; }
        if (waiting[0].revents) {
            memset(reply, 0, sizeof reply); received = recv(connection, reply, sizeof reply - 1, 0);
            char *exit_value = strstr(reply, "\"exit\":");
            if (received > 0 && exit_value) { int status = atoi(exit_value + 7); close(application_fd); close(connection); return status; }
            if (received <= 0) waiting[0].fd = -1;
        }
        if (!running && waiting[0].fd < 0) break;
    }
    close(application_fd); close(connection); return 0;
fallback:
    if (cwd >= 0) close(cwd);
    if (application_fd >= 0) close(application_fd);
    close(connection);
    return run_here(program, argc - first, argv + first);
}
