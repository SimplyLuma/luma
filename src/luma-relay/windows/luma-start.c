/* SPDX-License-Identifier: Apache-2.0 */
/*
 * luma-start.exe PROGRAM [ARGUMENTS]
 *
 * Starts a program the way Windows starts what a person opens: as an ordinary
 * user. Wine gives everything it starts the rights of an administrator, and
 * programs say so in their titles or refuse to run. A program that asks for
 * these rights in its manifest still gets them, as after "Yes" in Windows.
 * Waits for the program and ends with its answer.
 */
#include <windows.h>

static WCHAR *after_own_name(WCHAR *line)
{
    WCHAR end = *line == '"' ? '"' : ' ';

    if (end == '"') line++;
    while (*line && *line != end) line++;
    if (*line == '"') line++;
    while (*line == ' ') line++;
    return line;
}

void start(void)
{
    WCHAR *line = after_own_name(GetCommandLineW());
    BYTE administrators[SECURITY_MAX_SID_SIZE];
    SID_AND_ATTRIBUTES without = {administrators, 0};
    STARTUPINFOW how = {sizeof(how)};
    PROCESS_INFORMATION program;
    HANDLE token = NULL, ordinary = NULL;
    DWORD size = sizeof(administrators), answer = 1;
    BOOL started = FALSE;

    if (!*line) ExitProcess(2);
    how.dwFlags = STARTF_USESTDHANDLES;
    how.hStdInput = GetStdHandle(STD_INPUT_HANDLE);
    how.hStdOutput = GetStdHandle(STD_OUTPUT_HANDLE);
    how.hStdError = GetStdHandle(STD_ERROR_HANDLE);
    if (OpenProcessToken(GetCurrentProcess(), TOKEN_ALL_ACCESS, &token) &&
        CreateWellKnownSid(WinBuiltinAdministratorsSid, NULL, administrators, &size) &&
        CreateRestrictedToken(token, 0, 1, &without, 0, NULL, 0, NULL, &ordinary))
        started = CreateProcessAsUserW(ordinary, NULL, line, NULL, NULL, TRUE, 0, NULL, NULL, &how, &program);
    if (!started)
        started = CreateProcessW(NULL, line, NULL, NULL, TRUE, 0, NULL, NULL, &how, &program);
    if (!started) ExitProcess(GetLastError());
    CloseHandle(program.hThread);
    WaitForSingleObject(program.hProcess, INFINITE);
    GetExitCodeProcess(program.hProcess, &answer);
    ExitProcess(answer);
}
