"""
The bridge to the Prolog engine: one long-lived ``swipl`` process that takes
a JSON request per line and answers with a JSON response per line.

A separate process instead of an embedded one, for three reasons. Any
SWI-Prolog from 9.0 on works, with nothing to compile at install time. A
solve that overruns can be stopped without taking Python down with it. And a
crash is an exception, not a segfault.
"""

from __future__ import annotations

import atexit
import json
import os
import queue
import shutil
import subprocess
import threading
import weakref
from fractions import Fraction
from pathlib import Path
from typing import Any, Optional

from .errors import EngineError, SwiPrologNotFound

SERVER = Path(__file__).parent / "pl" / "server.pl"
MIN_VERSION = (9, 0, 0)

#: Seconds past the engine's own time limit before the process is stopped.
GRACE = 20.0

INSTALL_HINT = """\
P2CLPFD needs SWI-Prolog 9.0 or newer, and it was not found.

  macOS          brew install swi-prolog
  Ubuntu/Debian  sudo apt install swi-prolog
  Windows        winget install SWI-Prolog.SWI-Prolog
  conda          conda install -c conda-forge swi-prolog

If it is installed somewhere unusual, point P2CLPFD_SWIPL at the swipl
executable. Then run: p2clpfd doctor"""


def find_swipl() -> str:
    """Path of the swipl executable, or :class:`SwiPrologNotFound`."""
    override = os.environ.get("P2CLPFD_SWIPL")
    if override:
        found = shutil.which(override)
        if not found:
            raise SwiPrologNotFound(
                f"P2CLPFD_SWIPL is set to {override!r}, which is not an executable."
            )
        return found
    if os.name == "nt":
        # The installer does not add itself to PATH. Looking here first also
        # keeps a swipl.exe that was planted beside a quote file from running,
        # because Windows searches the current folder before PATH.
        for root in filter(None, map(os.environ.get, ("ProgramFiles", "ProgramFiles(x86)"))):
            candidate = Path(root) / "swipl" / "bin" / "swipl.exe"
            if candidate.exists():
                return str(candidate)
    found = shutil.which("swipl")
    if not found:
        raise SwiPrologNotFound(INSTALL_HINT)
    return found


def swipl_version(path: str) -> tuple[int, ...]:
    """(9, 0, 4) for "SWI-Prolog version 9.0.4 for x86_64-linux"."""
    try:
        out = subprocess.run(
            [path, "--version"], capture_output=True, text=True, timeout=30
        ).stdout
        words = out.split()
        return tuple(int(n) for n in words[words.index("version") + 1].split("."))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return ()


def _encode(value: Any) -> Any:
    if isinstance(value, Fraction):
        if value.denominator == 1:
            return value.numerator
        return {"$q": [value.numerator, value.denominator]}
    raise TypeError(f"cannot send {type(value).__name__} to the engine")


def _decode(obj: dict) -> Any:
    """Exact rationals travel as {"$q": [num, den]}; hand back a number."""
    if len(obj) == 1 and "$q" in obj:
        num, den = obj["$q"]
        return num / den
    return obj


_LIVE: "weakref.WeakSet[Engine]" = weakref.WeakSet()


@atexit.register
def _close_all() -> None:
    for engine in list(_LIVE):
        engine.close()


class Engine:
    """One Prolog process. Started on first use, restarted after a failure."""

    def __init__(self, swipl: Optional[str] = None) -> None:
        self._swipl = swipl
        self._proc: Optional[subprocess.Popen] = None
        self._lines: "queue.Queue[Optional[str]]" = queue.Queue()
        self._lock = threading.Lock()
        self._facts: Optional[list] = None
        self._loaded: Optional[list] = None
        self._errors: list[str] = []
        self._pumps: list[threading.Thread] = []
        _LIVE.add(self)

    # ── life cycle ──

    def _start(self) -> None:
        path = self._swipl or find_swipl()
        env = dict(os.environ, LC_ALL="C.UTF-8")
        try:
            self._proc = subprocess.Popen(
                [path, "-f", "none", "-q", "-O", "-g", "main", "-t", "halt", str(SERVER)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, encoding="utf-8", errors="replace", env=env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except OSError as exc:
            raise SwiPrologNotFound(f"could not start {path}: {exc}") from exc
        self._loaded = None
        self._lines = queue.Queue()
        self._errors, self._pumps = [], []
        for stream, sink, at_end in (
            (self._proc.stdout, self._lines.put, (None,)),
            (self._proc.stderr, self._errors.append, ()),
        ):
            pump = threading.Thread(target=_pump, args=(stream, sink, at_end), daemon=True)
            pump.start()
            self._pumps.append(pump)

    def close(self) -> None:
        proc, self._proc = self._proc, None
        self._loaded = None
        if proc is None:
            return
        proc.kill()
        proc.wait()
        for pump in self._pumps:
            pump.join(timeout=1)  # they close the pipes they read
        if proc.stdin:
            try:
                proc.stdin.close()
            except OSError:
                pass  # it was mid-write when it stopped

    def version(self) -> str:
        """The version of SWI-Prolog, such as "9.0.4"."""
        return ".".join(map(str, swipl_version(self._swipl or find_swipl()))) or "unknown"

    # ── requests ──

    def load(self, facts: list) -> None:
        """Set the facts later requests run against. Sent only when changed."""
        self._facts = facts

    def ask(self, op: str, time_limit: float = 30.0, **args: Any) -> dict:
        """
        Run one operation and return its answer.

        Raises:
            SwiPrologNotFound: there is no engine to run.
            EngineError: it failed, or ignored its time limit.
        """
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                self.close()
                self._start()
            if self._facts is not None and self._loaded != self._facts:
                self._exchange({"op": "load", "facts": self._facts}, 120.0)
                self._loaded = self._facts
            request = {"op": op, "time_limit": time_limit, **args}
            # Scenarios each get the limit, so the wait has to cover them all.
            runs = max(1, len(args.get("scenarios") or ()))
            return self._exchange(request, time_limit * runs + GRACE)

    def _exchange(self, request: dict, wait: float) -> dict:
        assert self._proc and self._proc.stdin
        message = json.dumps(request, default=_encode, allow_nan=False) + "\n"
        try:
            self._proc.stdin.write(message)
            self._proc.stdin.flush()
            line = self._lines.get(timeout=wait)
        except queue.Empty:
            self.close()
            raise EngineError(
                f"the engine did not answer within {wait:.0f} seconds and was stopped"
            ) from None
        except BaseException as exc:
            # Whatever it was doing, its next line would answer the wrong question.
            errors = self._stderr()
            self.close()
            if errors and isinstance(exc, OSError):
                raise EngineError(f"the engine stopped: {errors}") from None
            raise
        if line is None:
            errors = self._stderr()
            version = swipl_version(self._swipl or find_swipl())
            self.close()
            if version and version < MIN_VERSION:
                raise SwiPrologNotFound(
                    f"SWI-Prolog {'.'.join(map(str, version))} is too old.\n\n{INSTALL_HINT}"
                )
            raise EngineError(f"the engine stopped: {errors or 'no reason given'}")
        answer = json.loads(line, object_hook=_decode)
        if "error" in answer:
            raise EngineError(answer["error"])
        return answer

    def _stderr(self) -> str:
        return "".join(self._errors[-20:]).strip()


def _pump(stream: Any, sink: Any, at_end: tuple) -> None:
    """Move lines to `sink`, then whatever marks the end of the stream."""
    try:
        with stream:
            for line in stream:
                sink(line)
    except (OSError, ValueError):
        pass  # closed or unreadable: either way nothing more will come
    finally:
        for marker in at_end:
            sink(marker)
