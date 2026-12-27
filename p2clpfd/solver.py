"""
The Python API.

    from p2clpfd import Solver

    s = Solver("quotes.csv")
    award = s.solve()
    print(award["tco"])

Every question is asked of the same loaded event and none of them changes it,
so calls can come in any order.
"""

from __future__ import annotations

import hashlib
import json
import os
from fractions import Fraction
from typing import Any, Optional, Union

from . import changes as _changes
from .engine import Engine
from .errors import DataError, SolveTimeout
from .model import Event, event_from_table
from .sheet import from_rows, from_text, read

#: Seconds one question may take before it answers with its best so far.
DEFAULT_TIME_LIMIT = 60.0
#: A day. Longer is a typo.
LONGEST_TIME_LIMIT = 86_400.0

Changes = Union[list, dict, str, None]


class Solver:
    """
    One sourcing event and the questions you can ask about it.

    Args:
        data: a file path to load, or rows as ``[{"part": ..., ...}, ...]``.
            Leave it out and call one of the load methods later.
        time_limit: seconds one question may take. A solve that runs into it
            returns the best award found and how far from proven it is.
        swipl: the SWI-Prolog executable, when it is not on PATH.
    """

    def __init__(
        self,
        data: Union[str, os.PathLike, list, None] = None,
        *,
        time_limit: float = DEFAULT_TIME_LIMIT,
        swipl: Optional[str] = None,
    ) -> None:
        self.time_limit = time_limit
        self._engine = Engine(swipl)
        self._event = Event()
        self._default_step: Optional[Fraction] = None
        self.source = None
        self.corrections = []
        if isinstance(data, list):
            self.load_rows(data)
        elif data is not None:
            self.load(os.fspath(data))

    def close(self) -> None:
        """Stop the engine. It starts again if another question is asked."""
        self._engine.close()

    def __enter__(self) -> "Solver":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    # ── loading ──

    def load(self, path: str, sheet: Optional[str] = None) -> dict:
        """
        Load a .csv, .tsv, .xlsx or .json file, replacing what was loaded.

        Raises:
            FileNotFoundError: no such file.
            DataError: a cell cannot be read. Names the line and the reason.
        """
        before = _digest(path)
        table = read(path, sheet)
        # The checksum goes into reports, so it has to be of what was read.
        if _digest(path) != before:
            raise DataError(f"{path} changed while it was being read. Try again")
        loaded = self._take(event_from_table(table))
        self.source = {"path": os.path.abspath(path), "name": os.path.basename(path), "sheet": sheet, "sha256": before}
        return loaded

    load_csv = load

    def load_text(self, text: str) -> dict:
        """Load CSV text."""
        return self._take(event_from_table(from_text(text)))

    def load_rows(self, rows: list) -> dict:
        """Load rows given as dicts, with the same columns a file has."""
        return self._take(event_from_table(from_rows(rows, "rows")))

    def _take(self, event: Event) -> dict:
        self._event = event
        #: Which file the event came from, or None when it was not a file.
        self.source: Optional[dict] = None
        #: Changes made to the file's data after reading it.
        self.corrections: list = []
        self._send()
        return {
            "status": "ok",
            "parts": len(event.parts),
            "suppliers": len(event.suppliers),
            "quotes": len(event.quotes()),
            "notes": [n["message"] for n in event.notes],
        }

    @property
    def event(self) -> Event:
        """The loaded event as facts. Treat it as read-only."""
        return self._event

    def correct(self, changes: Changes) -> None:
        """Fix the loaded data itself, for every later question. Reports list what was changed."""
        self._event = _changes.apply(self._event, changes)
        # A copy, in the form a report can hold: the caller may reuse theirs.
        self.corrections += json.loads(json.dumps(changes if isinstance(changes, list) else [changes], default=str))
        self._send()

    def engine_version(self) -> str:
        """The version of SWI-Prolog in use, such as "9.0.4"."""
        return self._engine.version()

    def _send(self) -> None:
        rows = self._event.rows()
        if self._default_step:
            rows.append(["default_increment", self._default_step * 10_000])
        self._engine.load(rows)

    def _ask(self, op: str, changes: Changes = None, time_limit: Optional[float] = None, **args: Any) -> dict:
        event = self._event
        if changes:
            event = _changes.apply(event, changes)
            args["patch"] = self._event.edits_to(event)
        # Nothing to buy costs nothing, and "0, proven" is no answer to give a buyer.
        if op not in ("validate", "rules") and event.facts and not any(k[0] == "demand" for k in event.facts):
            raise DataError("no part has a demand quantity, so there is nothing to buy. Fill in the demand column")
        return self._engine.ask(op, self._limit(time_limit), **{k: v for k, v in args.items() if v is not None})

    def _limit(self, time_limit: Optional[float]) -> float:
        limit = float(self.time_limit if time_limit is None else time_limit)
        if not 0 < limit <= LONGEST_TIME_LIMIT:
            raise DataError(f"the time limit must be above 0 and at most {LONGEST_TIME_LIMIT:,.0f} seconds, not {limit:g}")
        return limit

    def _named(self, supplier: Optional[str], part: Optional[str]) -> dict:
        """Check names before asking, so a typo is an error, not an empty answer."""
        given = {"supplier": supplier, "part": part}
        return {k: _changes._known(self._event, k, v, {}) for k, v in given.items() if v is not None}

    # ── the award ──

    def solve(self, max_cost: Optional[float] = None, *, changes: Changes = None,
              time_limit: Optional[float] = None) -> Optional[dict]:
        """
        The cheapest award that satisfies every rule.

        Args:
            max_cost: a budget. No award above it is returned.
            changes: a what-if to apply first. See :mod:`p2clpfd.changes`.
            time_limit: seconds, overriding the solver's own.

        Returns:
            None when the rules make an award impossible, else a dict:
            ``tco``; ``allocations`` per part; ``optimal``, True when no
            cheaper legal award exists; and when it is False, ``lower_bound``
            and ``gap_pct``, the most that could still be saved. ``left_out``
            is there when parts have quotes but no demand, and names them.

        Raises:
            SolveTimeout: time ran out before any legal award was found.
        """
        award = _award(self._ask("solve", changes, time_limit, max_cost=self._scaled(max_cost)))
        return _with_left_out(award, _changes.apply(self._event, changes) if changes else self._event)

    def _scaled(self, money: Optional[float]) -> Optional[Fraction]:
        """Money in the engine's unit, the smallest one the event uses."""
        return None if money is None else Fraction(str(money)) * self._event.money_scale()

    def solve_with_grid(self, increment_pct: float) -> Optional[dict]:
        """Solve with every award a multiple of `increment_pct` % of demand."""
        saved = self._default_step
        self.set_award_grid(increment_pct)
        try:
            return self.solve()
        finally:
            self._default_step = saved
            self._send()

    def set_award_grid(self, increment_pct: Optional[float]) -> dict:
        """
        Award in round steps: 5 gives splits like 60/35/5. None or 0 lifts it.

        A part whose file row sets share_increment keeps its own step. The
        answer is then the best award on that grid, which can cost a little
        more than the best award overall.
        """
        step = Fraction(str(increment_pct)) if increment_pct else None
        if step is not None and (step < 0 or (100 / step).denominator != 1):
            raise DataError(f"an award step must divide 100, and {increment_pct} does not. Try 5, 10 or 25.")
        self._default_step = step
        self._send()
        return self.award_grid

    @property
    def award_grid(self) -> dict:
        """The award steps in force: ``requested`` and ``per_part``."""
        return {
            "requested": _plain(self._default_step),
            "per_part": {k[1]: _plain(v) for k, v in self._event.facts.items() if k[0] == "share_increment"},
        }

    def solve_multiperiod(self, *, time_limit: Optional[float] = None) -> Optional[dict]:
        """
        Buy across periods, ahead of need where that is cheaper.

        Needs a ``period`` column. Returns None when no plan covers demand,
        else ``tco`` (holding cost included) and ``plan``, one entry per part
        and period. ``rules_not_applied`` names rules in the file that this
        model leaves out.

        Raises:
            DataError: the event has no periods.
        """
        answer = self._ask("plan", None, time_limit)
        if answer["status"] == "no_periods":
            raise DataError("this event has no period column, so there is nothing to plan over time")
        return _award(answer)

    # ── what if ──

    def compare_scenarios(self, scenarios: Union[list, dict], *, time_limit: Optional[float] = None) -> dict:
        """
        Price several what-ifs side by side.

        Args:
            scenarios: ``[{"name": ..., "changes": [...]}, ...]``. The first
                is what the others are measured against, so start with one
                that changes nothing. See :mod:`p2clpfd.changes`.

        Returns:
            ``results`` (name, status, tco, and the award) and ``deltas``
            (name, delta, pct) against the first.
        """
        wanted = _changes.scenarios(scenarios)
        batch, idle = [], set()
        for item in wanted:
            try:
                after = _changes.apply(self._event, item["changes"])
            except DataError as exc:
                raise DataError(f"scenario {item['name']!r}: {exc}") from None
            edits = self._event.edits_to(after)
            if item["changes"] and not edits:
                idle.add(item["name"])
            batch.append({"name": "", "patch": edits})  # answers come back in order
        answers = self._engine.ask("scenarios", self._limit(time_limit), scenarios=batch)["results"]

        results = []
        for item, answer in zip(wanted, answers):
            row = {"name": item["name"], "status": _WORDS.get(answer["status"], answer["status"]),
                   "tco": answer.get("tco")}
            if row["status"] == "ok":
                row.update({k: v for k, v in _award(answer).items() if k not in row})
            if item["name"] in idle:
                row["note"] = "These changes match what the event already says, so nothing moved."
            results.append(row)
        base = results[0]["tco"]
        deltas = [
            {"name": r["name"], "delta": _tidy(r["tco"] - base),
             "pct": round((r["tco"] - base) * 100 / base, 2) if base else 0.0}
            for r in results[1:] if r["tco"] is not None and base is not None
        ]
        return {"results": results, "deltas": deltas}

    # ── where the money is ──

    def sensitivity(self, step: Optional[int] = None, *, time_limit: Optional[float] = None) -> dict:
        """
        What each rule the award is pressed against is costing.

        Every such rule is loosened a step and the event solved again, so the
        savings are exact.

        Args:
            step: how many units to loosen a quantity by; percentages then
                move by one point. Left out, quantities move by a tenth and
                percentages by five points, which is a change worth asking for.

        Returns:
            ``status``, ``tco``, ``binding_constraints`` and
            ``negotiation_levers``, the largest saving first. ``not_priced``
            counts rules the time limit left no room for.
        """
        answer = self._levers(step, time_limit)
        answer.pop("solution", None)
        return answer

    def _levers(self, step: Optional[int], time_limit: Optional[float]) -> dict:
        if step is not None and step < 1:
            raise DataError("the step must be 1 or more")
        answer = self._ask("levers", None, time_limit, step=step)
        answer["status"] = _WORDS.get(answer["status"], answer["status"])
        return answer

    def targets(self, supplier: Optional[str] = None, part: Optional[str] = None, *, limit: int = 25,
                time_limit: Optional[float] = None) -> dict:
        """
        The price at which each losing quote would start to win.

        Returns:
            ``targets``, the smallest gap first: ``quoted_price``,
            ``winning_quote`` and ``gap_pct`` for each losing quote. At
            exactly the winning quote they tie with today's award.
        """
        answer = self._ask("targets", None, time_limit, limit=limit, **self._named(supplier, part))
        return {**answer, "status": _WORDS.get(answer["status"], answer["status"])}

    def why(self, supplier: str, part: str, *, share_pct: Optional[float] = None, qty: Optional[int] = None,
            time_limit: Optional[float] = None) -> dict:
        """
        Why a supplier won what they won on a part, or why nothing.

        Args:
            share_pct, qty: also price giving them at least this much. Left
                out, the smallest award they accept is priced.

        Returns:
            ``status``: ok, no_quote, disqualified (with ``reasons``),
            own_rules (their minimum exceeds their maximum) or infeasible.
            When ok: ``awarded``, ``extra_cost`` of ``asked`` units, and for
            a loser ``winning_quote``.
        """
        ppm = None if share_pct is None else Fraction(str(share_pct)) * 10_000
        return self._ask("why", None, time_limit, share=ppm, qty=qty, **self._named(supplier, part))

    def diagnose(self, *, time_limit: Optional[float] = None) -> dict:
        """
        Why no award is possible, and the smallest changes that make one.

        Returns:
            ``status``: feasible, parts_blocked (with ``parts``, each with its
            own ``fixes``) or portfolio_blocked (with ``fixes``). Each fix is
            enough on its own: ``enough`` is the nearest limit that works, or
            None when the rule has to go.
        """
        return self._ask("diagnose", None, time_limit)

    # ── the data ──

    def validate(self) -> dict:
        """
        Problems in the data, before anyone trusts a number from it.

        Returns:
            ``status``: error (the answer would be wrong or impossible),
            warning (it looks unintended) or ok; and ``issues``, each with a
            ``severity``, a ``kind`` and a plain ``message``.
        """
        report = self._ask("validate")
        report.pop("seconds", None)
        issues = [*self._event.notes, *report["issues"]]
        status = report["status"]
        return {
            "status": "warning" if status == "ok" and any(n["severity"] == "warning" for n in issues) else status,
            "issue_count": len(issues),
            "issues": issues,
        }

    def rules(self) -> dict:
        """The event read back, with defaults filled in and landed costs computed."""
        answer = self._ask("rules")
        answer.pop("seconds", None)
        return answer

    def disqualified(self) -> list:
        """Quotes ruled out before price: ``[{part, supplier, reasons}, ...]``."""
        return self.rules()["excluded"]

    def rebates(self) -> list:
        """Rebates on offer: ``[{supplier, threshold, pct}, ...]``."""
        return [
            {"supplier": k[1], "threshold": int(v[0]), "pct": _plain(v[1])}
            for k, v in self._event.facts.items() if k[0] == "rebate"
        ]

    def solve_trace(self, max_cost: Optional[float] = None) -> dict:
        """
        The range each supplier could still be given after each kind of rule.

        Returns:
            ``phases`` in order, each with ``vars``: part, supplier, min, max
            and size, how many quantities are left. The last is the award.
        """
        return self._ask("trace", max_cost=self._scaled(max_cost))

    # ── the reading ──

    def advise(self, sensitivity_step: Optional[int] = None) -> dict:
        """What to do about this event: ``verdict``, ``findings`` and ``tco``."""
        return self.assess(sensitivity_step)["advice"]

    def assess(self, sensitivity_step: Optional[int] = None) -> dict:
        """Everything :meth:`advise` is based on, and the advice."""
        from .judgment import advise

        validation = self.validate()
        priced = self._levers(sensitivity_step, None)
        answer = priced.pop("solution")
        timed_out = answer["status"] == "unknown"
        solution = None if timed_out else _with_left_out(_award(answer), self._event)
        facts = {
            "validation": validation,
            "solution": solution,
            "timed_out": timed_out,
            "sensitivity": priced if solution else None,
            "targets": self.targets(time_limit=min(10.0, self.time_limit)) if solution else None,
            "diagnosis": None if solution or timed_out else self.diagnose(),
            "disqualified": self.disqualified(),
            "rebates": self.rebates(),
        }
        return {**facts, "solve_seconds": answer["seconds"], "advice": advise(**facts)}


def _digest(path: str) -> str:
    """SHA-256 of a file, or "" for one that is missing, which read() reports better."""
    if not os.path.isfile(path):
        return ""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _with_left_out(award: Optional[dict], event: Event) -> Optional[dict]:
    """Name the parts an award does not cover, so that nobody takes it for the whole event."""
    missing = event.without_demand()
    if award is not None and missing:
        award["left_out"] = missing
    return award


# ── answers ───────────────────────────────────────────────────────────────

_WORDS = {"optimal": "ok", "feasible": "ok"}


def _plain(value: Optional[Fraction]) -> Any:
    if value is None:
        return None
    return int(value) if value.denominator == 1 else float(value)


def _tidy(value: float) -> Any:
    """Differences of decimals pick up noise in the last places."""
    value = round(value, 6)
    return int(value) if value == int(value) else value


def _award(answer: dict) -> Optional[dict]:
    """An engine answer as the public award."""
    status = answer["status"]
    if status == "infeasible":
        return None
    if status == "unknown":
        raise SolveTimeout(
            "the time limit passed before a legal award was found. The rules may conflict: "
            "try diagnose, or allow more time"
        )
    award = {k: v for k, v in answer.items() if k != "bound"}
    award["status"] = "ok"
    award["optimal"] = status == "optimal"
    if not award["optimal"]:
        tco, bound = answer["tco"], answer["bound"]
        award["lower_bound"] = bound
        award["gap_pct"] = (tco - bound) * 100 / tco if tco else 0.0
    return award
