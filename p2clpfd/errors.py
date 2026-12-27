"""Exceptions with messages written for the person at the keyboard."""

from __future__ import annotations


class P2CLPFDError(Exception):
    """Base class for everything this package raises on purpose."""


class DataError(P2CLPFDError, ValueError):
    """The input cannot be read as a sourcing event. Says where and why."""


class SwiPrologNotFound(P2CLPFDError, RuntimeError):
    """SWI-Prolog, which runs the engine, is not installed or is too old."""


class EngineError(P2CLPFDError, RuntimeError):
    """The engine failed on valid input. This is a bug worth reporting."""


class SolveTimeout(P2CLPFDError, TimeoutError):
    """The time limit passed before any legal award was found."""
