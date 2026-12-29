"""How numbers and rules are written, in one place so every output agrees."""

from __future__ import annotations

from typing import Any, Optional

#: Rules whose limit is a percentage rather than a quantity.
SHARE_RULES = frozenset({"share_min", "share_max", "max_global_share", "max_route_share", "min_award"})
#: Rules whose limit is a percentage of the award's spend, and an amount of money.
SPEND_SHARE_RULES = frozenset({"spend_share_cap", "group_share_min", "group_share_max"})
MONEY_RULES = frozenset({"spend_cap", "min_total_award"})


def money(value: Any) -> str:
    """A total: 19,534 or 50,125.20. Cents only where they exist."""
    if not isinstance(value, (int, float)):
        return str(value)
    if abs(value - round(value)) < 0.005:
        return f"{round(value):,}"
    return f"{value:,.2f}"


def price(value: Any) -> str:
    """A unit price: as many decimals as it has, up to four."""
    if not isinstance(value, (int, float)):
        return str(value)
    text = f"{value:,.4f}".rstrip("0").rstrip(".")
    whole, dot, decimals = text.partition(".")
    return f"{whole}.{decimals.ljust(2, '0')}" if dot else whole


def units(value: Any) -> str:
    return f"{value:,}" if isinstance(value, int) else str(value)


def span(low: int, least: int, high: int) -> str:
    """What a supplier can still win: "0 or 75 to 150", or one number."""
    if low == high:
        return units(low)
    if low == 0 and least > 1:
        return f"0 or {units(least)}" + (f" to {units(high)}" if high > least else "")
    return f"{units(low)} to {units(high)}"


def percent(value: Any) -> str:
    """12% or 0.5%, and never 0% for something that is not zero."""
    if not isinstance(value, (int, float)):
        return f"{value}%"
    if value and abs(value) < 0.01:
        return f"{value:.1g}%" if abs(value) >= 1e-4 else "under 0.0001%"
    return f"{round(value, 2):g}%"


def limit(rule: str, value: Any) -> str:
    """A rule's limit in its own unit."""
    if rule == "max_lead_time":
        return f"{units(value)} days"
    if rule in MONEY_RULES:
        return money(value)
    return percent(value) if rule in SHARE_RULES | SPEND_SHARE_RULES | {"min_otif"} else units(value)


def share(part: float, whole: float) -> float:
    return 0.0 if not whole else round(part * 100 / whole, 1)


def rule_name(row: dict) -> str:
    """A rule as a buyer would say it: "supplier2's capacity on part1"."""
    who, part, route, group = row.get("supplier"), row.get("part"), row.get("route"), row.get("group")
    names = {
        "capacity": f"{who}'s capacity on {part}",
        "global_capacity": f"{who}'s total capacity",
        "max_global_share": f"the share cap on {who}",
        "share_max": f"{who}'s maximum share of {part}",
        "share_min": f"{who}'s minimum share of {part}",
        "moq": f"{who}'s minimum order on {part}",
        "min_suppliers": f"the minimum number of suppliers on {part}",
        "max_suppliers": f"the maximum number of suppliers on {part}",
        "route_capacity": f"the ceiling on route {route}",
        "max_route_share": f"the share cap on route {route}",
        "share_increment": f"the award steps on {part}",
        "max_lead_time": f"the lead time limit on {part or 'every part'}",
        "min_award": f"the smallest award allowed on {part}",
        "required_cert": f"the certificates required on {part}",
        "spend_cap": f"the spend limit on {who}",
        "spend_share_cap": f"{who}'s maximum share of spend" if who else "every supplier's maximum share of spend",
        "min_total_award": f"the smallest total award {who} accepts",
        "group_share_min": f"the minimum share of spend for {group} suppliers",
        "group_share_max": f"the maximum share of spend for {group} suppliers",
        "max_total_suppliers": "the maximum number of suppliers in all",
        "min_otif": "the on-time delivery minimum",
    }
    kind = str(row.get("constraint", ""))
    return names.get(kind, kind.replace("_", " "))


def fix(row: dict) -> str:
    """One way out of an impossible event, as an instruction."""
    name, enough = rule_name(row), row.get("enough")
    now = row.get("limit")
    if enough is None:
        return f"drop {name}"
    kind = row["constraint"]
    verb = "raise" if now is None or enough > now else "lower"
    was = "" if now is None else f" (now {limit(kind, now)})"
    return f"{verb} {name} to {limit(kind, enough)}{was}"


def no_fix(diagnosis: dict) -> str:
    """What an empty list of fixes means, which depends on whether every change was tried."""
    if diagnosis.get("complete", True):
        return "No single change is enough: more than one rule has to give."
    return "Time ran out before a way out was found. Allow more time to look further."


def broken(rule: dict) -> str:
    """What an exception breaks: "lead time 45 days, limit 40 days"."""
    kind, actual, most = rule["constraint"], rule["actual"], rule["limit"]
    if kind == "required_cert":
        return f"no {most} certificate"
    if kind == "min_suppliers":
        return f"the only supplier, {most} asked for"
    name = {"max_lead_time": "lead time", "min_otif": "on-time delivery", "share_max": "share", "min_award": "share",
            "capacity": "quantity", "moq": "quantity"}[kind]
    least = "minimum" if kind in ("min_otif", "min_award", "moq") else "limit"
    said = "not given" if actual is None else limit(kind, actual)
    return f"{name} {said}, {least} {limit(kind, most)}"


def no_award_because(reason: dict) -> str:
    """Why a what-if has no award, in a sentence or two."""
    parts, said = reason["parts"], []
    if parts:
        said.append(f"{listed(parts, 5)} cannot be sourced under {'its' if len(parts) == 1 else 'their'} own rules.")
    if reason["across_parts"]:
        said.append("The limits across parts cannot all hold" + (" either." if parts else "."))
    return "No award satisfies every rule. " + " ".join(said)


def listed(items: list, most: int = 3, joiner: str = "and") -> str:
    """"a, b and c", or "a, b, c and 7 more"."""
    items = [str(i) for i in items]
    if len(items) > most:
        return ", ".join(items[:most]) + f" and {len(items) - most} more"
    if len(items) < 2:
        return "".join(items)
    return ", ".join(items[:-1]) + f" {joiner} {items[-1]}"


def proof(award: Optional[dict]) -> str:
    """The claim an award can honestly make about itself."""
    if not award or award.get("optimal", True):
        claim = "Proven: no cheaper award satisfies the rules."
    else:
        claim = (f"Legal, and at most {percent(award['gap_pct'])} "
                 f"({money(award['tco'] - award['lower_bound'])}) above the cheapest possible.")
    return claim + left_out(award)


def left_out(award: Optional[dict]) -> str:
    """The parts an award says nothing about, or nothing."""
    parts = (award or {}).get("left_out")
    return f" NOT INCLUDED, because no demand is given: {listed(parts, 10)}." if parts else ""
