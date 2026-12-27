"""
Check a saved award without trusting the program that made it.

A report carries a record: the file's checksum, the settings and the award.
:func:`verify` holds that record against the quote file. The rules are applied
here in plain Python that shares no code with the Prolog engine, so a mistake
would have to be made twice, in two languages, to go unnoticed.

It checks the record inside a report, not the words around it. Anyone who can
edit a report can edit its text, so compare the total and the quantities that
``verify`` prints with the ones you were sent.
"""

from __future__ import annotations

import html
import json
import re
from fractions import Fraction
from math import ceil, floor
from pathlib import Path
from typing import Any, Optional

from .errors import DataError, P2CLPFDError, SolveTimeout
from .model import Event
from .text import money, percent, units

_RECORD = re.compile(r'<pre id="p2clpfd-record" hidden>(.*?)</pre>', re.S)
#: What a record holds of a report's payload.
RECORDED = ("generated_at", "version", "engine", "source", "corrections", "award_grid", "tco", "allocation")

#: Facts :func:`check` applies. One outside this list is named, never skipped quietly.
_APPLIED = {
    "demand", "cost", "tier", "capacity", "moq", "share_min", "share_max", "fixed_cost", "min_suppliers",
    "max_suppliers", "dual_source", "min_award", "share_increment", "global_capacity", "max_global_share", "noncost_adjustment",
    "region", "fx_rate", "logistics_cost", "rebate", "supplier_route", "route_capacity", "max_route_share", "otif",
    "rebate_tier", "spend_cap", "spend_share_cap", "min_total_award", "supplier_group", "group_share_min", "group_share_max",
    "max_total_suppliers", "bundle_cost", "bundle_moq", "bundle_fixed", "min_otif", "lead_time", "max_lead_time", "certification", "required_cert",
}
#: Facts that only a plan over time uses. An award has no periods.
_PLAN_ONLY = {"period_demand", "period_capacity", "holding_cost"}


def embed(payload: dict) -> str:
    """The record as hidden text to put inside a report. Not a script, which mail filters object to."""
    record = {k: payload[k] for k in RECORDED if payload.get(k) is not None}
    record["source"] = {k: v for k, v in record.get("source", {}).items() if k != "path"}
    return f'<pre id="p2clpfd-record" hidden>{html.escape(json.dumps(record, separators=(",", ":")))}</pre>'


def read_record(path: str) -> dict:
    """
    The record in a report, from ``report -o x.html`` or ``report --json``.

    Raises:
        DataError: the file holds none.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise DataError(f"could not read {path}: {exc}") from None
    found = _RECORD.search(text)
    try:
        record = json.loads(html.unescape(found.group(1)) if found else text)
    except (ValueError, RecursionError):
        record = None
    if not isinstance(record, dict) or not isinstance(record.get("source"), dict) or "allocation" not in record:
        raise DataError(f"{path} holds no award to check. Give a report made with p2clpfd report, version 1.0 or later")
    if not record["allocation"]:
        raise DataError(f"{path} says that no award was possible, so there is none to check")
    return record


# ── the rules, a second time ──────────────────────────────────────────────


def check(event: Event, award: dict, grid: Optional[dict] = None) -> dict:
    """
    Apply every rule of `event` to an award and add its cost up again.

    Returns:
        ``problems``, one sentence per broken rule or wrong amount;
        ``not_checked``, rules in the event this function does not know; and
        ``tco``, the cost as computed here.
    """
    facts = dict(event.facts)
    for key in sorted(k for k in event.facts if k[0] == "tier"):
        facts.setdefault(("breaks", *key[1:3]), []).append((key[3], facts[key]))
    for key in sorted(k for k in event.facts if k[0] == "required_cert"):
        facts.setdefault(("required_certs", key[1]), []).append(key[2])
    problems: list[str] = []
    get = facts.get

    given: dict[str, dict[str, dict]] = {}
    for entry in award.get("allocations", []):
        rows = given.setdefault(entry["part"], {})
        for row in entry["suppliers"]:
            if row["supplier"] in rows:
                problems.append(f"{row['supplier']} is listed twice on {entry['part']}.")
            rows[row["supplier"]] = row

    demand = {k[1]: v for k, v in facts.items() if k[0] == "demand"}
    volume = sum(demand.values())
    for part in given.keys() - demand.keys():
        problems.append(f"{part} is awarded but is not in the data.")

    quoted = {(k[1], k[2]) for k in facts if k[0] in ("cost", "tier")}
    quoted |= {(k[1], k[3]) for k in facts if k[0] == "bundle_cost"}
    promised: dict[str, list] = {}
    for key, pct in facts.items():
        if key[0] == "share_min" and pct > 0 and (key[2], key[1]) in quoted:
            promised.setdefault(key[1], []).append((key[2], pct))

    won: dict[str, Fraction] = {}
    spend: dict[str, Fraction] = {}
    default_step = (grid or {}).get("requested")
    for part, need in demand.items():
        rows = {s: r for s, r in given.get(part, {}).items() if r["qty"] != 0}
        total = sum(r["qty"] for r in rows.values())
        if total != need:
            problems.append(f"{part} needs {units(need)} but {units(total)} are awarded.")
        least = max(get(("min_suppliers", part), 0), 2 if ("dual_source", part) in facts else 0)
        most = get(("max_suppliers", part))
        if len(rows) < least:
            problems.append(f"{part} needs at least {units(least)} suppliers and has {len(rows)}.")
        if most is not None and len(rows) > most:
            problems.append(f"{part} may have at most {units(most)} suppliers and has {len(rows)}.")
        for supplier, least_pct in promised.get(part, ()):
            if rows.get(supplier, {"qty": 0})["qty"] * 100 < least_pct * need:
                problems.append(f"{supplier} was promised at least {percent(_n(least_pct))} of {part}.")
        step = get(("share_increment", part), Fraction(str(default_step)) if default_step else None)
        for supplier, row in rows.items():
            who, qty = f"{supplier} on {part}", row["qty"]
            if not isinstance(qty, int) or qty < 0:
                problems.append(f"{who} is awarded {qty}, which is not a whole quantity.")
                continue
            problems += [f"{who} {why}" for why in _broken(facts, supplier, part, qty, need, step, row.get("bundle"))]
            price = _landed(facts, supplier, part, qty, row.get("bundle"))
            if price is None:
                problems.append(f"{who} is awarded {units(qty)}, which they did not quote a price for.")
                continue
            fixed = get(("fixed_cost", supplier, part) if "bundle" not in row else ("bundle_fixed", supplier, row["bundle"], part), Fraction(0))
            for what, stated, real in (("unit cost", row["unit_cost"], price), ("subtotal", row["subtotal"], price * qty),
                                       ("one-off cost", row["fixed_cost"], fixed)):
                if not _same(stated, real):
                    problems.append(f"{who} shows a {what} of {stated}, but the data gives {_n(real)}.")
            won[supplier] = won.get(supplier, Fraction(0)) + qty
            spend[supplier] = spend.get(supplier, Fraction(0)) + price * qty + fixed

    routes: dict[str, Fraction] = {}
    cost = Fraction(0)
    for supplier, quantity in won.items():
        problems += _over(supplier, quantity, volume, get(("global_capacity", supplier)), get(("max_global_share", supplier)))
        route = get(("supplier_route", supplier))
        if route is not None:
            routes[route] = routes.get(route, Fraction(0)) + quantity
        cost += spend[supplier] * (100 - _rebate(facts, supplier, quantity, spend[supplier])) / 100
    for route, quantity in routes.items():
        problems += _over(f"route {route}", quantity, volume, get(("route_capacity", route)), get(("max_route_share", route)))
    problems += _spend_rules(facts, spend)
    for supplier, bundle in {(s, r["bundle"]) for rows in given.values() for s, r in rows.items() if r["qty"] and "bundle" in r}:
        for part in sorted(k[3] for k in facts if k[:3] == ("bundle_cost", supplier, bundle)):
            row = given.get(part, {}).get(supplier, {"qty": 0})
            if not row["qty"] or row.get("bundle") != bundle:
                problems.append(f"{supplier} is paid the prices of bundle {bundle} without winning {part} in it.")
    if not problems and not _same(award["tco"], cost):
        problems.append(f"The total is given as {money(award['tco'])}, but the award adds up to {money(_n(cost))}.")

    unknown = {k[0] for k in event.facts} - _APPLIED - _PLAN_ONLY
    return {"problems": problems, "not_checked": sorted(unknown), "tco": _n(cost)}


def _rebate(facts: dict, supplier: str, quantity: Fraction, spend: Fraction) -> Fraction:
    """The % off that a supplier's whole award earns."""
    threshold, pct = facts.get(("rebate", supplier), (None, None))
    earned = [pct] if threshold is not None and quantity >= threshold else []
    for key, pct in facts.items():
        if key[:2] == ("rebate_tier", supplier) and (quantity if key[2] == "units" else spend) >= key[3]:
            earned.append(pct)
    return max(earned, default=Fraction(0))


def _spend_rules(facts: dict, spend: dict[str, Fraction]) -> list[str]:
    """The rules on money and on the number of suppliers that an award breaks. Spend is before rebates."""
    get, out, total = facts.get, [], sum(spend.values())
    groups: dict[str, Fraction] = {}
    for supplier, amount in sorted(spend.items()):
        most, most_pct, least = (get((rule, supplier)) for rule in ("spend_cap", "spend_share_cap", "min_total_award"))
        if most is not None and amount > most:
            out.append(f"{supplier} is paid {money(_n(amount))}, above the limit of {money(_n(most))}.")
        if most_pct is not None and amount * 100 > most_pct * total:
            out.append(f"{supplier} has more than {percent(_n(most_pct))} of the spend.")
        if least is not None and amount < least:
            out.append(f"{supplier} is paid {money(_n(amount))}, below the {money(_n(least))} they need to take part.")
        group = get(("supplier_group", supplier))
        groups[group] = groups.get(group, Fraction(0)) + amount
    for key, pct in sorted((k, v) for k, v in facts.items() if k[0] in ("group_share_min", "group_share_max")):
        amount = groups.get(key[1], Fraction(0)) * 100
        if amount < pct * total if key[0] == "group_share_min" else amount > pct * total:
            out.append(f"Group {key[1]} has {'less' if key[0] == 'group_share_min' else 'more'} than {percent(_n(pct))} of the spend.")
    most = get(("max_total_suppliers",))
    if most is not None and len(spend) > most:
        out.append(f"{len(spend)} suppliers are used, and at most {units(most)} may be.")
    return out


def _broken(facts: dict, supplier: str, part: str, qty: int, need: Fraction, step: Optional[Fraction],
            bundle: Optional[str] = None) -> list[str]:
    """The rules on one quote that an award of `qty` breaks."""
    get, out = facts.get, []
    smallest, largest, most_pct = get(("moq", supplier, part)), get(("capacity", supplier, part)), get(("share_max", part, supplier))
    if bundle is not None:
        smallest = get(("bundle_moq", supplier, bundle, part), need)
    if smallest is not None and qty < smallest:
        out.append(f"is awarded {units(qty)}, below their minimum order of {units(smallest)}.")
    if qty * 100 < get(("min_award", part), 0) * need:
        out.append(f"is awarded {units(qty)}, less than the {percent(_n(get(('min_award', part))))} of the part that anyone awarded it must get.")
    if largest is not None and qty > largest:
        out.append(f"is awarded {units(qty)}, above their capacity of {units(largest)}.")
    if most_pct is not None and qty * 100 > most_pct * need:
        out.append(f"is awarded {units(qty)}, more than their {percent(_n(most_pct))} of the part.")
    if step:
        steps = qty * 100 / (need * step)
        if qty not in {round_(n * step * need / 100) for n in (floor(steps), ceil(steps)) for round_ in (floor, ceil)}:
            out.append(f"is awarded {units(qty)}, which is not a step of {percent(_n(step))}.")
    record, target = get(("otif", supplier)), get(("min_otif",))
    if target is not None and (record is None or record < target):
        out.append("misses the on-time delivery requirement.")
    days, deadline = get(("lead_time", supplier, part)), get(("max_lead_time", part))
    if deadline is not None and (days is None or days > deadline):
        out.append("misses the lead time requirement.")
    missing = [c for c in get(("required_certs", part), ()) if ("certification", supplier, c) not in facts]
    if missing:
        out.append(f"does not hold {', '.join(missing)}.")
    return out


def _over(who: str, quantity: Fraction, volume: Fraction, most: Optional[Fraction], most_pct: Optional[Fraction]) -> list[str]:
    out = []
    if most is not None and quantity > most:
        out.append(f"{who} carries {units(quantity)} in total, above the limit of {units(most)}.")
    if most_pct is not None and quantity * 100 > most_pct * volume:
        out.append(f"{who} carries more than {percent(_n(most_pct))} of all volume.")
    return out


def _landed(facts: dict, supplier: str, part: str, qty: int, bundle: Optional[str] = None) -> Optional[Fraction]:
    """The price per unit with exchange rate, freight and adjustment."""
    raw, start = facts.get(("cost", supplier, part)), 0
    for at, price in facts.get(("breaks", supplier, part), ()):
        if start <= at <= qty:
            raw, start = price, at
    if bundle is not None:
        raw = facts.get(("bundle_cost", supplier, bundle, part))
    if raw is None:
        return None
    region = facts.get(("region", supplier))
    return (raw * facts.get(("fx_rate", region), Fraction(100)) / 100 + facts.get(("logistics_cost", region), 0)
            + facts.get(("noncost_adjustment", supplier), 0))


def _same(stated: Any, real: Fraction) -> bool:
    """Equal, but for the last digits a decimal number in JSON cannot hold."""
    return isinstance(stated, (int, float)) and abs(Fraction(stated) - real) <= abs(real) / 10**12


def _n(value: Fraction) -> Any:
    value = Fraction(value)
    return int(value) if value.denominator == 1 else float(value)


# ── the whole check ───────────────────────────────────────────────────────


def verify(report: str, quotes: str, *, solve: bool = True, time_limit: Optional[float] = None) -> dict:
    """
    Hold a saved award against the quote file it was made from.

    Args:
        report: a report made by ``p2clpfd report``, as HTML or JSON.
        quotes: the quote file.
        solve: also solve again, to confirm that nothing cheaper exists.
            Without it no SWI-Prolog is needed.

    Returns:
        ``status`` (ok or failed) and ``checks``, each with a ``name``, a
        ``result`` (passed, failed or skipped) and a ``message``. Also what
        narrows them: ``corrections``, ``award_step`` and ``left_out``.
    """
    record = read_record(report)
    try:
        return _verify(record, quotes, solve, time_limit)
    except P2CLPFDError:
        raise
    except (KeyError, TypeError, AttributeError, ValueError, OverflowError) as exc:
        raise DataError(f"the award in {report} is damaged ({type(exc).__name__}: {exc})") from None


def _verify(record: dict, quotes: str, solve: bool, time_limit: Optional[float]) -> dict:
    from .solver import DEFAULT_TIME_LIMIT, Solver

    award, source = record["allocation"], record["source"]
    corrections = record.get("corrections") or []
    step = (record.get("award_grid") or {}).get("requested")
    # Said with the result, because each makes "every rule" and "cheapest" mean something narrower.
    after = " after the changes listed below" if corrections else ""
    checks: list[dict] = []

    def add(name: str, result: str, message: str) -> None:
        checks.append({"name": name, "result": result, "message": message})

    with Solver(time_limit=DEFAULT_TIME_LIMIT if time_limit is None else time_limit) as solver:
        solver.load(quotes, source.get("sheet"))
        if solver.source["sha256"] == source.get("sha256"):
            add("same file", "passed", "The quote file is the one the award was made from, byte for byte.")
        else:
            add("same file", "failed", "The quote file is not the one the award was made from: its checksum differs.")
        if corrections:
            solver.correct(corrections)
        found = check(solver.event, award, record.get("award_grid"))
        missing = solver.event.without_demand()
        if missing != award.get("left_out", []):
            found["problems"].append(f"The report names other parts without demand than the file has: {', '.join(missing) or 'none'}.")
        if found["problems"]:
            add("rules and total", "failed", " ".join(found["problems"][:10]))
        elif found["not_checked"]:
            add("rules and total", "failed", f"These rules cannot be checked here: {', '.join(found['not_checked'])}.")
        else:
            add("rules and total", "passed",
                f"The award keeps every rule in the file{after} and adds up to {money(found['tco'])}.")
        if solve:
            result, message = _solve_again(solver, award, step)
            add("cheapest", result, message + (f" This is{after}." if after and result == "passed" else ""))
        else:
            add("cheapest", "skipped", "Not solved again, so whether a cheaper award exists was not checked.")
    return {
        "status": "failed" if any(c["result"] == "failed" for c in checks) else "ok",
        "tco": award["tco"], "generated_at": record.get("generated_at"), "version": record.get("version"),
        "source": source, "corrections": corrections, "award_step": step, "left_out": missing,
        "allocations": award["allocations"], "checks": checks,
    }


def _solve_again(solver: Any, award: dict, step: Any) -> tuple[str, str]:
    solver.set_award_grid(step)
    try:
        again = solver.solve()
    except SolveTimeout:
        return "skipped", "Solving again ran out of time. Allow more with --time-limit."
    if again is None:
        return "failed", "Solving again finds that no award is possible."
    within = f" in steps of {percent(step)}" if step else ""
    gap = again["tco"] - award["tco"]
    if abs(gap) <= abs(award["tco"]) * 1e-12:
        return "passed", (f"Solved again: no cheaper award exists{within}." if again["optimal"]
                          else "Solved again to the same cost, without proof that nothing is cheaper.")
    if gap > 0:
        if not again["optimal"]:
            return "skipped", "Solving again ran out of time before it matched this award. Allow more with --time-limit."
        return "failed", f"Solving again finds {money(again['tco'])} as the lowest cost, so the award is too cheap to be legal."
    if award.get("optimal"):
        return "failed", f"A cheaper award exists: {money(again['tco'])}. This one was called the cheapest."
    return "passed", (f"The award was not claimed to be the cheapest, and solving again finds one for {money(again['tco'])}.")
