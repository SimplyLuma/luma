// SPDX-License-Identifier: Apache-2.0
// luma-hop-auth --user NAME: check NAME's password (one line on stdin) with the PAM service "luma-hop".
// Runs as that user, unprivileged; pam_unix checks the caller's own password through unix_chkpwd.
// Exit 0 accepted, 1 wrong, 2 account locked or expired, 3 usage or internal error. Never prints the password.
#include <pwd.h>
#include <security/pam_appl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static char secret[1024];

static int conv(int n, const struct pam_message **msg, struct pam_response **resp, void *data) {
  (void)data;
  struct pam_response *r = calloc((size_t)n, sizeof *r);
  if (!r) return PAM_BUF_ERR;
  for (int i = 0; i < n; i++) {
    if (msg[i]->msg_style == PAM_PROMPT_ECHO_OFF || msg[i]->msg_style == PAM_PROMPT_ECHO_ON) {
      r[i].resp = strdup(secret);
      if (!r[i].resp) { free(r); return PAM_BUF_ERR; }
    }
  }
  *resp = r;
  return PAM_SUCCESS;
}

int main(int argc, char **argv) {
  if (argc != 3 || strcmp(argv[1], "--user") != 0) return 3;
  struct passwd *pw = getpwuid(getuid());
  if (!pw || strcmp(pw->pw_name, argv[2]) != 0) return 3;  // only the caller's own account
  if (!fgets(secret, sizeof secret, stdin)) return 3;
  secret[strcspn(secret, "\n")] = 0;
  struct pam_conv c = { conv, NULL };
  pam_handle_t *h = NULL;
  int rc = pam_start("luma-hop", pw->pw_name, &c, &h);
  if (rc == PAM_SUCCESS) rc = pam_set_item(h, PAM_RHOST, "luma-hop");
  if (rc == PAM_SUCCESS) rc = pam_authenticate(h, PAM_DISALLOW_NULL_AUTHTOK);
  if (rc == PAM_SUCCESS) rc = pam_acct_mgmt(h, 0);
  explicit_bzero(secret, sizeof secret);
  if (h) pam_end(h, rc);
  switch (rc) {
    case PAM_SUCCESS: return 0;
    case PAM_AUTH_ERR: case PAM_USER_UNKNOWN: case PAM_CRED_INSUFFICIENT: return 1;
    case PAM_MAXTRIES: case PAM_ACCT_EXPIRED: case PAM_NEW_AUTHTOK_REQD: case PAM_PERM_DENIED: return 2;
    default: return 3;
  }
}
