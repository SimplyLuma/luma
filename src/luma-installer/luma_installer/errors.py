import re


class InstallerError(Exception):
    """A failure in Valet's own words: a sentence the person can read as it is."""


class BackendError(InstallerError):
    """What a tool (flatpak, podman, rpm-ostree, pkexec) said when it failed.

    ``plain`` turns it into Valet's sentence once the application's name and
    what was asked for are known."""


_VERBS = {'install': 'installed', 'remove': 'uninstalled'}


#: What the system says about one file, in words that need no path.
_SYSTEM = {
    'operation not permitted': 'one of its files can’t be changed',
    'read-only file system': 'its disk can’t be written to',
    'input/output error': 'its disk reported an error',
    'device or resource busy': 'one of its files is in use',
    'text file busy': 'one of its files is in use',
}


def tool_message(stdout: str, stderr: str, fallback: str) -> str:
    """The line in which a tool says why it failed.

    That is an "error:" line, else the last thing on stderr. Only a tool that
    wrote nothing there is quoted from stdout, where progress goes
    ("Uninstalling app/org.example.App/x86_64/stable")."""
    said = [line.strip() for line in stderr.splitlines() if line.strip()]
    failed = [line for line in said if re.match(r'(?i)(\w[\w -]*: )?(error|fatal|failed)\b', line)]
    progress = [line.strip() for line in stdout.splitlines() if line.strip()]
    return next((lines[-1] for lines in (failed, said, progress) if lines), fallback)


#: dnf5's and apt's ways to say that no software source has a needed package.
_MISSING = (re.compile(r'nothing provides (\S+?)(?:\(\)\S*)?(?: [<>=]+ \S+)? needed by'),
            re.compile(r'Depends: (\S+)(?: \([^)]*\))? but it is not installable'))


def missing_requirement(output: str) -> str:
    """Valet's sentence when the package needs something no software source has,
    else "". A maker's package often needs a second one that only the maker's
    own software source has."""
    names = list(dict.fromkeys(name for pattern in _MISSING for name in pattern.findall(output)))
    if not names:
        return ''
    needed = ' and '.join(names) if len(names) < 3 else f'{names[0]} and {len(names) - 1} more parts'
    return (f'This app also needs {needed}, which isn’t in the file or in the software sources Luma uses for it. '
            'If its maker’s website has commands for Fedora, install it with those: they bring everything it needs.')


def plain(error, name: str, action: str) -> str:
    """One sentence with the reason, for the window. ``action`` is install or remove."""
    if not isinstance(error, BackendError):
        return str(error)
    from .depot_errors import classify
    text = str(error)
    lower = text.lower()
    start = f'{name} couldn’t be {_VERBS[action]}'
    kind = classify(error)
    if 'request dismissed' in lower:
        return f'{name} wasn’t {_VERBS[action]} because the password question was closed.'
    if kind == 'authorization':
        return f'{start} because this account isn’t allowed to, or permission wasn’t given.'
    if kind == 'space':
        return f'{start} because this computer is out of space. Free some space and try again.'
    if kind == 'network':
        return f'{start} because its source couldn’t be reached. Check your connection and try again.'
    if kind == 'verification':
        return f'{start} because its signature couldn’t be checked.'
    system = next((words for said, words in _SYSTEM.items() if said in lower), '')
    if system:
        return f'{start} because {system}.'
    needed = re.search(r"can't remove \S+, it is needed for: (.+)", text, re.IGNORECASE)
    if needed:
        return f'{start} because it’s still needed by {needed[1].strip().rstrip(".")}.'
    # The tool's own reason, without its prefixes ("error: Failed to uninstall
    # org.example.App: "), as the end of the sentence.
    reason = re.sub(r'^(?:[\w-]+: )?(?:error|fatal)\b:?\s*', '', text, flags=re.IGNORECASE)
    reason = re.sub(r'^(?:error [a-z]+ing: )+', '', reason, flags=re.IGNORECASE)
    reason = re.sub(r'^(?:failed to|can(?:no|’|\')t) (?:un)?install [^\s:]+(?: \S+)?:\s*', '', reason, flags=re.IGNORECASE)
    reason = reason.strip().rstrip('.')
    return f'{start}: {reason}.' if reason else f'{start}.'
