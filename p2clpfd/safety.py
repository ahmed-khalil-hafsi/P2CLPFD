"""
What is refused before it is read, written or believed.

A quote file comes from a supplier, and an agent acts on text it was given, so
neither is trusted. The limits here are far above any real sourcing event.
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

from .errors import DataError

#: Bytes read from a file, and from one worksheet once it is unpacked.
MOST_BYTES = 100 * 1024 * 1024
#: Columns in an Excel sheet. Excel itself stops here.
MOST_COLUMNS = 16_384
#: Characters in a part or supplier name.
LONGEST_NAME = 300

#: Folders an agent may use, separated like PATH. Unset means any folder.
FOLDERS = "P2CLPFD_ALLOWED_DIRS"
READABLE = (".csv", ".tsv", ".xlsx", ".xlsm", ".json")
#: In every report, so that a report can be told from any other web page.
REPORT_MARK = '<meta name="generator" content="P2CLPFD">'

#: Words the engine or a careless export uses for "nothing" or "anything".
_NOT_NAMES = {"*", "null", "true", "false"}
#: Invisible, but part of how some scripts are spelled.
_JOINERS = "\u200c\u200d"


def clean_name(text: str) -> str:
    """
    A name as it looks. Two that look the same must be the same supplier, or
    a cap on one of them is no cap at all.

    Raises ValueError with the reason when it cannot be a name.
    """
    if text.isascii() and text.isprintable():
        name = " ".join(text.split())
    else:
        name = "".join(
            c for c in " ".join(unicodedata.normalize("NFC", text).split())
            if c in _JOINERS or unicodedata.category(c) not in ("Cc", "Cf", "Cs")
        ).strip()
    if text and not name.strip(_JOINERS):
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


def allowed_path(path: str, write: bool = False) -> str:
    """
    The real location of a file an agent asked for, if it may have it.

    Agents read quote files and write reports, and nothing else: a planted
    instruction must not turn either tool on a key file or a shell profile.

    Raises:
        DataError: it may not. Says why.
    """
    real = Path(os.path.realpath(os.path.expanduser(path)))
    folders = [os.path.realpath(os.path.expanduser(f)) for f in os.environ.get(FOLDERS, "").split(os.pathsep) if f]
    if folders and not any(real.is_relative_to(f) for f in folders):
        raise DataError(f"{path} is outside the folders this server may use, set in {FOLDERS}: {', '.join(folders)}")
    kinds = (".html", ".htm") if write else READABLE
    if real.suffix.lower() not in kinds:
        raise DataError(f"{path} is not a {' or '.join(kinds)} file, so it was not {'written' if write else 'read'}")
    if write and real.exists() and not _is_report(real):
        raise DataError(f"{path} already exists and is not a P2CLPFD report, so it was not replaced. Choose another name")
    return str(real)


def _is_report(file: Path) -> bool:
    try:
        with open(file, encoding="utf-8", errors="replace") as fh:
            return REPORT_MARK in fh.read(1000)
    except OSError:
        return False


def write_whole(path: str, text: str) -> None:
    """Write a file so that a crash or a full disk leaves the old one, never half of a new one."""
    target = os.path.realpath(path)
    draft = f"{target}.{os.getpid()}.tmp"
    try:
        with open(draft, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(draft, target)
    finally:
        if os.path.exists(draft):
            os.unlink(draft)
