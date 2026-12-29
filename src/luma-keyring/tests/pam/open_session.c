// SPDX-License-Identifier: MPL-2.0
/*
 * open-session SERVICE USER RUNTIME_DIR: a password sign-in as gdm runs it,
 * for the tests: pam_authenticate, then pam_open_session on the same handle.
 *
 * Run as root. The password is standard input (one line) and answers the
 * auth stack's prompt; only a module can set PAM_AUTHTOK. RUNTIME_DIR is
 * set as XDG_RUNTIME_DIR as pam_systemd sets it ("-" for none). A prompt
 * in the session phase is printed as "prompt: TEXT" and fails. Prints
 * "result: N"; the exit status is the PAM result.
 *
 * open-session SERVICE USER RUNTIME_DIR unlock: a session that is already
 * running is unlocked instead: pam_authenticate, then pam_setcred with
 * PAM_REINITIALIZE_CRED only if it passed, and no session phase.
 */

#define _GNU_SOURCE
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <security/pam_appl.h>

static bool in_session;

static int conversation(int count, const struct pam_message **messages,
                        struct pam_response **responses, void *data)
{
	const char *password = data;
	struct pam_response *reply = calloc((size_t)count, sizeof(*reply));

	if (reply == NULL)
		return PAM_BUF_ERR;
	for (int i = 0; i < count; i++) {
		int style = messages[i]->msg_style;
		bool prompt = style == PAM_PROMPT_ECHO_OFF || style == PAM_PROMPT_ECHO_ON;

		if (in_session || !prompt) {
			printf("%s: %s\n", prompt ? "prompt" : "message", messages[i]->msg);
			if (prompt) {
				free(reply);
				return PAM_CONV_ERR;
			}
			continue;
		}
		reply[i].resp = strdup(password);
	}
	*responses = reply;
	return PAM_SUCCESS;
}

int main(int argc, char **argv)
{
	struct pam_conv conv = { conversation, NULL };
	pam_handle_t *pamh = NULL;
	char *line = NULL, variable[4096];
	size_t size = 0;
	ssize_t length;
	int result;

	if (argc != 4 && !(argc == 5 && strcmp(argv[4], "unlock") == 0)) {
		fprintf(stderr, "usage: %s SERVICE USER RUNTIME_DIR [unlock]\n", argv[0]);
		return 2;
	}
	length = getline(&line, &size, stdin);
	if (length < 0)
		return 2;
	if (length > 0 && line[length - 1] == '\n')
		line[length - 1] = '\0';
	conv.appdata_ptr = line;
	result = pam_start(argv[1], argv[2], &conv, &pamh);
	/* A sign-in without a password is a stack that never prompted. */
	if (result == PAM_SUCCESS && (line[0] != '\0' || argc == 5))
		result = pam_authenticate(pamh, 0);
	if (argc == 5) {
		in_session = true;
		if (result == PAM_SUCCESS)
			pam_setcred(pamh, PAM_REINITIALIZE_CRED);
		printf("result: %d\n", result);
		pam_end(pamh, result);
		free(line);
		return result;
	}
	if (result == PAM_SUCCESS && strcmp(argv[3], "-") != 0) {
		snprintf(variable, sizeof(variable), "XDG_RUNTIME_DIR=%s", argv[3]);
		result = pam_putenv(pamh, variable);
	}
	in_session = true;
	if (result == PAM_SUCCESS)
		result = pam_open_session(pamh, 0);
	if (result == PAM_SUCCESS)
		pam_close_session(pamh, 0);
	printf("result: %d\n", result);
	pam_end(pamh, result);
	free(line);
	return result;
}
