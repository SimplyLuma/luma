"""Values in Wine's registry files, changed while no Wine of that environment runs."""
from __future__ import annotations


def _escape(value: str) -> str:
    """A string as Wine's registry files spell it."""
    result = ""
    for character in value:
        if character in '\\"':
            result += "\\" + character
        elif ord(character) < 127:
            result += character
        else:
            encoded = character.encode("utf-16-be")
            result += "".join(f"\\x{encoded[i]:02x}{encoded[i + 1]:02x}" for i in range(0, len(encoded), 2))
    return result


def set_values(text: str, section: str, values: dict[str, str]) -> str:
    """Set values of one key in a registry file. ``values`` maps a name to its spelled value."""
    head = f"[{_escape(section)}]"
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.lower().startswith(head.lower())), None)
    if start is None:
        lines += ["", head]
        start = len(lines) - 1
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("[")), len(lines))
    left = dict(values)
    for index in range(start + 1, end):
        for name in list(left):
            if lines[index].lower().startswith(f'"{_escape(name).lower()}"='):
                lines[index] = f'"{_escape(name)}"={left.pop(name)}'
    insert = start + 1
    while insert < end and lines[insert].startswith("#"):
        insert += 1
    lines[insert:insert] = [f'"{_escape(name)}"={value}' for name, value in left.items()]
    return "\n".join(lines) + "\n"
