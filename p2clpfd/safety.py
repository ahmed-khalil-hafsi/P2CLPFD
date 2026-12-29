"""
What is refused before it is read, written or believed.

A quote file comes from a supplier, and an agent acts on text it was given, so
neither is trusted. The limits here are far above any real sourcing event.
"""

from __future__ import annotations

import os
import secrets
import unicodedata
from pathlib import Path

from .errors import DataError

#: Bytes read from a file, and from one worksheet once it is unpacked.
MOST_BYTES = 100 * 1024 * 1024
#: Columns in an Excel sheet. Excel itself stops here.
MOST_COLUMNS = 16_384
#: Cells in an Excel sheet, counting the empty ones before the last filled one of each row.
MOST_CELLS = 10_000_000
#: Characters in a part or supplier name.
LONGEST_NAME = 300

#: Folders an agent may use, separated like PATH. Unset means any folder.
FOLDERS = "P2CLPFD_ALLOWED_DIRS"
READABLE = (".csv", ".tsv", ".xlsx", ".xlsm", ".json")
#: The first line of every award written as CSV, for the same reason.
AWARD_HEADER = "part,supplier,quantity,unit_cost,subtotal,one_off_cost"
#: In every report, so that a report can be told from any other web page.
REPORT_MARK = '<meta name="generator" content="P2CLPFD">'

#: Words the engine or a careless export uses for "nothing" or "anything".
_NOT_NAMES = {"*", "null", "true", "false"}
#: Invisible, but part of how some scripts are spelled.
_JOINERS = "\u200c\u200d"
#: Characters that show as nothing although Unicode files them under letters or marks.
_BLANK = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180F), (0x2065, 0x2065), (0x2800, 0x2800),
          (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0xE0000, 0xE0FFF))


def _invisible(c: str) -> bool:
    if c in _JOINERS:
        return False
    return unicodedata.category(c) in ("Cc", "Cf", "Cs") or any(a <= ord(c) <= b for a, b in _BLANK)


def _joins(text: list, at: int) -> bool:
    """Is this joiner inside a word of a script that uses them, such as Persian or Hindi?"""
    around = text[at - 1:at] + text[at + 1:at + 2]
    return len(around) == 2 and all(ord(c) >= 0x0590 and unicodedata.category(c)[0] in "LM" for c in around)


def clean_name(text: str) -> str:
    """
    A name as it looks. Two that look the same must be the same supplier, or
    a cap on one of them is no cap at all.

    Raises ValueError with the reason when it cannot be a name.
    """
    if text.isascii() and text.isprintable():
        name = " ".join(text.split())
    else:
        shown = [" " if c.isspace() else c for c in unicodedata.normalize("NFC", text) if c.isspace() or not _invisible(c)]
        name = " ".join("".join(c for i, c in enumerate(shown) if c not in _JOINERS or _joins(shown, i)).split())
    if text and not name:
        raise ValueError("has no visible characters")
    if name in _NOT_NAMES:
        raise ValueError("is a placeholder, not a name")
    if len(name) > LONGEST_NAME:
        raise ValueError(f"is longer than {LONGEST_NAME} characters")
    return name


def printable(text: str) -> str:
    """Text without the control characters that can rewrite a terminal."""
    if text.isprintable():
        return text
    return "".join(c for c in text if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Cs") or c in _JOINERS)


def allowed_path(path: str, write: bool = False, kinds: tuple = (".html", ".htm")) -> str:
    """
    The real location of a file an agent asked for, if it may have it.

    Agents read quote files and write reports, and nothing else: a planted
    instruction must not turn either tool on a key file or a shell profile.

    Raises:
        DataError: it may not. Says why.
    """
    real = Path(os.path.realpath(os.path.expanduser(path)))
    limit = os.environ.get(FOLDERS)
    folders = [os.path.realpath(os.path.expanduser(f)) for f in (limit or "").split(os.pathsep) if f.strip()]
    if limit is not None and not folders:
        # Most likely a launcher's own variable was empty. Reading that as "no limit" would hide it.
        raise DataError(f"{FOLDERS} is set but names no folder, so no file can be used. Name one, or unset it")
    if folders and not any(real.is_relative_to(f) for f in folders):
        raise DataError(f"{path} is outside the folders this server may use, set in {FOLDERS}: {', '.join(folders)}")
    kinds = kinds if write else READABLE
    if real.suffix.lower() not in kinds:
        raise DataError(f"{path} is not a {' or '.join(kinds)} file, so it was not {'written' if write else 'read'}")
    if write and real.exists() and not _is_report(real):
        raise DataError(f"{path} already exists and is not something P2CLPFD wrote, so it was not replaced. Choose another name")
    return str(real)


def _is_report(file: Path) -> bool:
    try:
        with open(file, encoding="utf-8", errors="replace") as fh:
            start = fh.read(1000)
            return start.startswith(AWARD_HEADER) if file.suffix.lower() == ".csv" else REPORT_MARK in start
    except OSError:
        return False


def write_whole(path: str, text: str) -> None:
    """Write a file so that a crash or a full disk leaves the old one, never half of a new one."""
    if os.path.exists(path) and not os.path.isfile(path):
        with open(path, "w", encoding="utf-8") as fh:  # a pipe or a device
            fh.write(text)
        return
    target = os.path.realpath(path)
    draft = f"{target}.{secrets.token_hex(4)}.tmp"
    mode = os.stat(target).st_mode & 0o777 if os.path.exists(target) else None
    made = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666 if mode is None else 0o600)
    try:
        with open(made, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(draft, mode)  # someone may have made it private
        os.replace(draft, target)
    finally:
        if os.path.exists(draft):
            os.unlink(draft)
