"""
The judgment layer: from an award to what to do about it.

The engine answers "what is the cheapest legal award?". Someone holding only
that number cannot tell whether the data behind it is sound, whether one
supplier is about to hold most of the spend, or which of twelve limits is the
one worth a phone call. This module supplies that reading. Every finding has:

    kind        a category, stable across versions
    severity    critical | warning | opportunity | info
    say_to_user one plain sentence, ready to quote
    detail      the numbers behind it

Findings are ordered by how much they should change what happens next. Where
a finding could repeat for hundreds of parts it is said once, with a count.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Optional

from .text import fix, limit, listed, money, percent, price, proof, rule_name, share, units

# Conventions, not mathematics: the knobs a category manager would argue about.
HIGH_CONCENTRATION = 60.0     # % of spend with one supplier
REBATE_NEAR_MISS = 0.15       # within 15% of a rebate threshold
MATERIAL_SAVING = 0.005       # a rule worth less than 0.5% of the total is noise
LARGE_SAVING = 0.02           # a rule worth over 2% leads the agenda
CLOSE_QUOTE = 5.0             # % a losing quote is over before it stops being close
TOKEN_SHARE = 0.02            # an award under 2% of a part is a token one
MOST_DOUBTS = 6               # warnings about the data said one by one
MOST_LEVERS = 5               # an agenda longer than this is not an agenda


@dataclass
class Finding:
    """One thing to know about this award."""

    kind: str
    severity: str
    say_to_user: str
    detail: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


_SEVERITY_ORDER = {"critical": 0, "warning": 1, "opportunity": 2, "info": 3}


# ── individual assessments ────────────────────────────────────────────────


def assess_data_quality(validation: dict) -> list[Finding]:
    """Is the input fit to decide on? An error outranks everything else."""
    issues = validation.get("issues", [])
    findings = []
    errors = [i for i in issues if i.get("severity") == "error"]
    if errors:
        more = f" ({len(errors) - 1} more like it)" if len(errors) > 1 else ""
        findings.append(Finding(
            kind="data_unfit", severity="critical",
            say_to_user=f"Fix the data before trusting this result: {errors[0]['message']}{more}",
            detail={"errors": errors},
        ))
    # Each doubt is a different question to the user, so each is said.
    suspect = sorted((i for i in issues if i.get("severity") == "warning"),
                     key=lambda i: i.get("kind") != "unread_sheet")
    for issue in suspect[:MOST_DOUBTS]:
        findings.append(Finding(
            kind="data_suspect", severity="warning",
            say_to_user=f"Check the data: {issue['message']}", detail={"warnings": [issue]},
        ))
    if len(suspect) > MOST_DOUBTS:
        findings.append(Finding(
            kind="data_suspect", severity="warning",
            say_to_user=f"The data check has {len(suspect) - MOST_DOUBTS} more warnings.",
            detail={"warnings": suspect[MOST_DOUBTS:]},
        ))
    return findings


#: Data errors that by themselves make an award impossible.
_BLOCKING = {
    "capacity_below_demand", "all_suppliers_disqualified", "share_minimums_exceed_demand",
    "share_maximums_below_demand", "share_min_over_max", "too_few_suppliers", "count_conflict",
    "no_quotes", "no_demand",
}


def assess_infeasibility(validation: dict, diagnosis: Optional[dict] = None) -> list[Finding]:
    """Say which rule stands in the way and how far it has to move."""
    diagnosis = diagnosis or {}
    blocking = [i for i in validation.get("issues", []) if i.get("kind") in _BLOCKING]
    ways: list[str] = []
    reason = blocking[0]["message"] if blocking else ""

    if diagnosis.get("status") == "parts_blocked":
        parts = diagnosis["parts"]
        names = [p["part"] for p in parts]
        hidden = diagnosis["blocked_parts"] - len(parts)
        if not reason:
            reason = (f"{listed(names, 5)}{f' and {hidden} more' if hidden else ''} cannot be sourced under "
                      f"{'its' if diagnosis['blocked_parts'] == 1 else 'their'} own rules.")
        ways = [fix(f) for f in parts[0]["fixes"]]
        if diagnosis.get("fixes_for_all"):
            ways = [fix(f) for f in diagnosis["fixes_for_all"]]
        elif diagnosis["blocked_parts"] > 1 and ways:
            reason += f" Taking {names[0]} first."
        if "across_parts_too" in diagnosis:
            reason += " The limits across parts cannot all hold either."
            if not diagnosis.get("fixes_for_all"):
                ways = []  # no exception for a part is enough here
    elif diagnosis.get("status") == "portfolio_blocked":
        reason = reason or "Every part can be sourced alone, but the limits across parts cannot all hold."
        ways = [fix(f) for f in diagnosis["fixes"]]

    if not reason:
        reason = "The rules conflict with each other."
    if ways:
        advice = f"{'Any one of these' if len(ways) > 1 else 'This'} is enough: {listed(ways, 4, 'or')}."
    else:
        advice = "No single rule is enough to change: more than one has to give."
    return [Finding(
        kind="infeasible_explained" if ways or blocking else "infeasible_unexplained",
        severity="critical",
        say_to_user=f"No award is possible with these rules. {reason} {advice}",
        detail={"blocking_issues": blocking, "diagnosis": diagnosis},
    )]


def _awarded(part: dict) -> list[dict]:
    return [s for s in part.get("suppliers", []) if s.get("qty", 0) > 0]


def assess_concentration(solution: dict) -> list[Finding]:
    """The supply risk that a cost objective has no opinion about."""
    findings = []
    spend: dict[str, float] = {}
    alone: list[tuple[str, str]] = []
    for part in solution.get("allocations", []):
        active = _awarded(part)
        for s in active:
            spend[s["supplier"]] = spend.get(s["supplier"], 0) + s.get("subtotal", 0) + s.get("fixed_cost", 0)
        if len(active) == 1:
            alone.append((part["part"], active[0]["supplier"]))

    if len(alone) == 1:
        part_name, supplier = alone[0]
        say = f"All of {part_name} comes from {supplier}. If they have a problem, you have no second source."
    elif alone:
        say = (f"{len(alone)} parts have a single source, including "
               + listed([f"{p} ({s})" for p, s in alone[:3]]) + ". A problem there leaves no fallback.")
    if alone:
        findings.append(Finding(
            kind="single_source", severity="warning", say_to_user=say,
            detail={"count": len(alone), "parts": [{"part": p, "supplier": s} for p, s in alone]},
        ))

    total = sum(spend.values())
    for supplier, amount in spend.items():
        held = share(amount, total)
        if held >= HIGH_CONCENTRATION:
            findings.append(Finding(
                kind="spend_concentration", severity="warning",
                say_to_user=(f"Spend is concentrated: {supplier} would hold {percent(held)} of it "
                             f"({money(amount)}), which is a lot of leverage to give one supplier."),
                detail={"supplier": supplier, "spend": amount, "share_pct": held},
            ))
    return findings


def assess_token_awards(solution: dict) -> list[Finding]:
    """
    Spot a second source that exists on paper only.

    "At least two suppliers" is cheapest to satisfy with one unit to the
    second. That is legal, optimal, and not what anyone meant.
    """
    tokens = []
    for part in solution.get("allocations", []):
        active = _awarded(part)
        volume = sum(s["qty"] for s in active)
        tokens += [
            {"part": part["part"], "supplier": s["supplier"], "qty": s["qty"], "of": volume}
            for s in active if len(active) > 1 and s["qty"] < volume * TOKEN_SHARE
        ]
    if not tokens:
        return []
    first = tokens[0]
    more = f" The same happens in {len(tokens) - 1} more place{'s' if len(tokens) > 2 else ''}." if len(tokens) > 1 else ""
    return [Finding(
        kind="token_award", severity="warning",
        say_to_user=(f"{first['supplier']} gets only {units(first['qty'])} of {units(first['of'])} {first['part']}, "
                     f"which meets a supplier-count rule without giving you a real second source.{more} "
                     f"Set a minimum share if you want one."),
        detail={"awards": tokens},
    )]


def assess_negotiation_levers(sensitivity: dict) -> list[Finding]:
    """Rank the rules the award is pressed against into an agenda."""
    tco = sensitivity.get("tco") or 0
    levers = sensitivity.get("negotiation_levers", [])
    if not tco:
        return []
    worthwhile = [r for r in levers if r.get("savings", 0) > tco * MATERIAL_SAVING][:MOST_LEVERS]
    findings = [
        Finding(
            kind="negotiation_lever",
            severity="opportunity" if lever["savings"] >= tco * LARGE_SAVING else "info",
            say_to_user=_lever_sentence(lever, tco),
            detail=lever,
        )
        for lever in worthwhile
    ]
    worthless = [r for r in levers if r.get("savings", 0) == 0]
    if worthless and not any(r.get("savings", 0) > 0 for r in levers) and not sensitivity.get("not_priced"):
        findings.append(Finding(
            kind="no_levers", severity="info",
            say_to_user=(f"No rule is worth negotiating: relaxing {listed([rule_name(r) for r in worthless])} "
                         f"would not lower the cost. Savings here have to come from better prices."),
            detail={"zero_value_constraints": worthless},
        ))
    return findings


def _lever_sentence(lever: dict, tco: float) -> str:
    saves = f"would save {money(lever['savings'])} ({percent(share(lever['savings'], tco))} of the total)"
    kind, new = lever.get("constraint", ""), lever.get("relaxed_limit")
    if kind == "min_suppliers":
        return f"The supplier-count rule on {lever.get('part')} has a price: allowing {new} instead {saves}."
    return f"Moving {rule_name(lever)} to {limit(kind, new)} {saves}."


def assess_close_quotes(targets: Optional[dict]) -> list[Finding]:
    """Losing quotes a small discount away from winning: the cheapest call to make."""
    close = [t for t in (targets or {}).get("targets", []) if 0 < t["gap_pct"] <= CLOSE_QUOTE][:3]
    return [
        Finding(
            kind="close_quote", severity="opportunity",
            say_to_user=(f"{t['supplier']} is {percent(t['gap_pct'])} away from winning {t['part']}: they quoted "
                         f"{price(t['quoted_price'])} and start to win below {price(t['winning_quote'])}."),
            detail=t,
        )
        for t in close
    ]


def assess_rebate_proximity(solution: dict, rebates: list[dict]) -> list[Finding]:
    """An award that lands just short of a rebate is a conversation to have."""
    volume: dict[str, int] = {}
    spend: dict[str, float] = {}
    for part in solution.get("allocations", []):
        for s in part.get("suppliers", []):
            volume[s["supplier"]] = volume.get(s["supplier"], 0) + s.get("qty", 0)
            spend[s["supplier"]] = spend.get(s["supplier"], 0) + s.get("subtotal", 0) + s.get("fixed_cost", 0)

    findings = []
    named = set()
    for rebate in sorted(rebates, key=lambda r: r["threshold"]):
        supplier, threshold = rebate["supplier"], rebate["threshold"]
        on_spend = rebate.get("basis") == "spend"
        actual = (spend if on_spend else volume).get(supplier, 0)
        gap = threshold - actual
        # Of several levels, only the next one up is within reach.
        if actual and 0 < gap <= threshold * REBATE_NEAR_MISS and (supplier, on_spend) not in named:
            named.add((supplier, on_spend))
            amount = money if on_spend else units
            findings.append(Finding(
                kind="rebate_near_miss", severity="opportunity",
                say_to_user=(f"You are {amount(gap)}{'' if on_spend else ' units'} short of {supplier}'s {percent(rebate['pct'])} rebate "
                             f"(it needs {amount(threshold)}{' of spend' if on_spend else ''}, the award has {amount(actual)}). Reaching it costs more than "
                             f"it returns at today's terms, so ask them to lower the threshold."),
                detail={"supplier": supplier, "threshold": threshold, "awarded": actual,
                        "gap": gap, "rebate_pct": rebate["pct"], "basis": rebate.get("basis", "units")},
            ))
    return findings


def assess_exclusions(disqualified: list[dict]) -> list[Finding]:
    """Why a supplier someone expected is not in the award."""
    if not disqualified:
        return []
    names = sorted({row["supplier"] for row in disqualified})
    return [Finding(
        kind="suppliers_excluded", severity="info",
        say_to_user=(f"Your qualification rules ruled out quotes from {listed(names, 5)} before price was considered. "
                     f"Check that those rules are current."),
        detail={"excluded": disqualified},
    )]


def assess_proof(solution: dict) -> list[Finding]:
    """An award short of proven says so."""
    if solution.get("optimal", True):
        return []
    return [Finding(
        kind="not_proven_optimal", severity="info", say_to_user=proof(solution),
        detail={"lower_bound": solution["lower_bound"], "gap_pct": solution["gap_pct"]},
    )]


# ── the whole reading ─────────────────────────────────────────────────────


def advise(
    solution: Optional[dict],
    validation: dict,
    sensitivity: Optional[dict] = None,
    disqualified: Optional[list[dict]] = None,
    rebates: Optional[list[dict]] = None,
    targets: Optional[dict] = None,
    diagnosis: Optional[dict] = None,
    timed_out: bool = False,
) -> dict:
    """
    The full reading of one sourcing decision, from what the solver returned.

    Returns:
        ``verdict``, one sentence to lead with; ``findings``, in the order to
        act on them; and ``tco``, or None when there is no award.
    """
    if solution is None:
        # An error that blocks the award is the reason, not a second problem.
        others = [i for i in validation.get("issues", []) if i.get("kind") not in _BLOCKING]
        findings = assess_data_quality({"issues": others})
        if timed_out:
            verdict = ("No award was found in the time allowed, and none was ruled out either. "
                       "Allow more time, or loosen the tightest rule.")
        else:
            verdict = "No award satisfies every rule. Something has to give before there is a price to quote."
            findings += assess_infeasibility(validation, diagnosis)
        return {"verdict": verdict, "findings": _ranked(findings), "tco": None}

    findings = assess_data_quality(validation)
    findings += assess_concentration(solution)
    findings += assess_token_awards(solution)
    findings += assess_negotiation_levers(sensitivity or {})
    findings += assess_close_quotes(targets)
    findings += assess_rebate_proximity(solution, rebates or [])
    findings += assess_exclusions(disqualified or [])
    findings += assess_proof(solution)
    ranked = _ranked(findings)
    return {"verdict": _verdict(solution, ranked), "findings": ranked, "tco": solution.get("tco")}


def _ranked(findings: list[Finding]) -> list[dict]:
    order = sorted(findings, key=lambda f: _SEVERITY_ORDER.get(f.severity, 99))
    return [f.to_dict() for f in order]


def _verdict(solution: dict, findings: list[dict]) -> str:
    """One line, pitched to the worst finding."""
    first: dict[str, str] = {}
    for f in findings:
        first.setdefault(f["severity"], f["say_to_user"])
    claim = f"The cheapest legal award costs {money(solution.get('tco', 0))}"
    if "critical" in first:
        return f"{claim}, but do not quote it yet. {first['critical']}"
    if "warning" in first:
        return f"{claim}. Before signing, look at this: {first['warning']}"
    if "opportunity" in first:
        return f"{claim}. {first['opportunity']}"
    return f"{claim}. Nothing about it looks risky, and no rule is costing you much. It is ready to go."
