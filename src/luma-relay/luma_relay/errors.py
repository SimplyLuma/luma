class RelayError(RuntimeError):
    """A bounded error safe to show in the Relay user interface.

    ``code`` says what went wrong for a caller that has its own words for it;
    the text is a plain sentence for one that has not. The codes are listed in
    ``CODES`` and stay as they are once released.
    """

    def __init__(self, message: str, code: str = "failed") -> None:
        super().__init__(message)
        self.code = code


CODES = {
    "failed": "anything without a reason of its own",
    "runtime-missing": "Wine or its sandbox is not on this device",
    "translator-missing": "this device cannot run programs for x86 processors",
    "wrong-processor": "a program for ARM on an x86 computer, or for a processor Windows no longer has",
    "no-space": "the disk is full",
    "prepare-failed": "the program's private environment could not be made",
    "no-display": "there is no desktop to open a window on",
    "file-changed": "the file changed between looking at it and starting it",
    "start-failed": "the program ended at once with an error",
    "installer-stopped": "the installer ended with an error, or the person closed it",
    "installer-nothing": "the installer finished and left no program to open",
    "still-open": "an earlier version of the program is open, so the new one can't be put in its place",
    "dotnet-offline": "the program needs .NET, which is not here yet, and there is no connection",
}
