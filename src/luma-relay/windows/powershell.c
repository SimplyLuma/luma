/*
 * SPDX-License-Identifier: Apache-2.0
 *
 * Stands where Windows has PowerShell. There is none here; Wine's own stand-in
 * answers "done" to everything. That is right for a script whose effect nobody
 * looks at, and wrong for a question: Electron's installers ask whether the
 * program is running with "if (...) { exit 0 } else { exit 1 }", and "yes"
 * stops them. A question is answered with no; they have another way to ask.
 */
#include <windows.h>

static BOOL contains(const WCHAR *text, const WCHAR *word)
{
    for (; *text; text++) {
        int i = 0;
        while (word[i] && (text[i] | 32) == word[i])
            i++;
        if (!word[i])
            return TRUE;
    }
    return FALSE;
}

void start(void)
{
    const WCHAR *line = GetCommandLineW();
    ExitProcess(contains(line, L"exit 0") && contains(line, L"exit 1") ? 1 : 0);
}
