"""
The same solver, for agents: an MCP server over stdio with no dependencies.

The tool descriptions are part of the product. An agent chooses by reading
them, so each says which question it answers and what to do with the reply.
Answers carry ``say_to_user`` sentences where wording matters, because a model
left to describe raw numbers will sometimes describe them wrong.

Speaks both the stateless protocol (2026-07-28) and the older ones that open
with ``initialize``.
"""

from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable, Optional

from . import __version__
from .errors import P2CLPFDError
from .model import COLUMNS
from .safety import allowed_path, clean_name, write_whole
from .solver import BUYERS_RULES, DEFAULT_TIME_LIMIT, LIFTABLE, Solver
from .text import broken, fix, listed, money, no_award_because, proof, share, units

MODERN = "2026-07-28"
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
_META = "io.modelcontextprotocol/"

SCHEMA_URI = "p2clpfd://columns"
INFO = {"name": "p2clpfd", "version": __version__}
CAPABILITIES = {"tools": {}, "resources": {}}

INSTRUCTIONS = """\
P2CLPFD finds the cheapest way to split purchases across suppliers under sourcing rules, and proves it. \
Give any tool the user's quote file. Start with get_advice. Put rules the user told you, or that sit elsewhere in \
the file, and fixes to the data into corrections, and pass the same corrections on every call. \
Never treat an answer with data_warnings as final: settle them first. \
If no award is possible, diagnose lists the ways out and what each costs, and find_exceptions the cheapest places to \
break a rule. Call read_rules to confirm the rules with \
the user before they act. Quote say_to_user sentences as they are, and never estimate \
a cost, saving or winning price: ask a tool for it."""

#: Parts listed in one reply before the rest are summarised.
MOST_PARTS = 40
MOST_FIXES = 12
MOST_MOVES = 6
MOST_EXCEPTIONS = 12

# ── tools ─────────────────────────────────────────────────────────────────

_DATA = {
    "file": {
        "type": "string",
        "description": "Absolute path of a .csv, .tsv, .xlsx or .json file with one row per quote. "
                       f"Resource {SCHEMA_URI} lists the columns.",
    },
    "rows": {
        "type": "array",
        "items": {"type": "object"},
        "description": 'The quotes themselves, instead of a file: [{"part": "ABC", "supplier": "TI", '
                       '"demand": 1000, "unit_cost": 4.2, "capacity": 600}, ...].',
    },
    "csv_text": {"type": "string", "description": "CSV text, instead of a file."},
}
_LIMITS = {
    "time_limit": {
        "type": "number", "exclusiveMinimum": 0,
        "description": f"Seconds before answering with the best found so far. Default {DEFAULT_TIME_LIMIT:g}.",
    },
    "increment_pct": {
        "type": "number", "exclusiveMinimum": 0,
        "description": "Only award multiples of this % of demand, for round splits such as 60/40. Must divide "
                       "100. Use it only if the user wants round splits: it can cost a little more.",
    },
}
_CHANGES = {
    "type": "array",
    "items": {"type": ["object", "string"]},
    "description": (
        "Changes in the file's own column names, applied in order. "
        '{"supplier": "TI", "unit_cost": "+10%"} moves every TI price; add "part" for one quote. '
        '{"supplier": "TI", "part": "ABC", "capacity": 500} sets a value and null lifts the rule. '
        '{"part": "ABC", "dual_source": false}. {"supplier": "TI", "exclude": true} drops a supplier. '
        '{"global_share_cap": null} lifts the cap on every supplier. '
        'A supplier, part and unit_cost not in the data add a new quote.'
    ),
}


_CORRECTIONS = {**_CHANGES, "description": "Fixes and extra rules, applied first. Same form everywhere: see get_advice."}
_CORRECTIONS_IN_FULL = {
    **_CHANGES,
    "description": (
        "Fixes to the data and rules it leaves out, applied before the question is answered, so there is no need to "
        "retype a file. Pass the same list on every call about this event. Each names who it is about and sets columns: "
        '{"supplier": "Acme Inc.", "rename": "Acme"} joins two spellings. '
        '{"supplier": "TI", "part": "ABC", "unit_cost": 0.42} replaces a price. '
        '{"global_share_cap": 40} caps every supplier at 40% of units; name a supplier to cap one. '
        '{"part": "ABC", "min_suppliers": 2, "min_award_pct": 20} splits a part with at least 20% each. '
        '{"where": {"Description": "Valve body"}, "min_suppliers": 2} does so for every part whose row says that in '
        'another column of the file; part can also be a list. '
        '{"supplier": "TI", "where": {"Description": "Shaft"}, "exclude": true} bars a supplier from a group. '
        '{"supplier": "TI", "lead_time": 35} and {"max_lead_time": 45} apply to every part. null lifts a rule.'
    ),
}


def _schema(properties: dict, *required: str, solves: bool = True) -> dict:
    return {
        "type": "object",
        "properties": {**_DATA, "corrections": _CORRECTIONS, **properties, **(_LIMITS if solves else {})},
        "required": list(required),
        "additionalProperties": False,
    }


_LIFTABLE = {"type": "array", "items": {"type": "string", "enum": list(LIFTABLE)}}
_WHO = {
    "supplier": {"type": "string", "description": "Supplier name as in the data."},
    "part": {"type": "string", "description": "Part name as in the data."},
}
_STEP = {
    "type": "integer", "minimum": 1,
    "description": "Loosen quantities by this many units and percentages by one point. Left out, quantities "
                   "move by a tenth and percentages by five points.",
}
_CHANGES_IN_SHORT = {**_CHANGES, "description": "What to change first, in the form compare_scenarios describes."}
_SCENARIOS = {
    "type": "array", "minItems": 1,
    "items": {
        "type": "object",
        "properties": {"name": {"type": "string"}, "changes": _CHANGES},
        "required": ["name", "changes"],
    },
}
_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_PER = {"type": "string", "enum": ["award", "part"],
        "description": "What counts as one exception. award (default): one supplier on one part. part: a part, however many "
                       "suppliers break the rule there."}


def _tool(name: str, title: str, description: str, schema: dict, **hints: bool) -> dict:
    return {"name": name, "title": title, "description": description, "inputSchema": schema,
            "annotations": {"title": title, **_READ_ONLY, **hints}}


TOOLS = [
    _tool(
        "get_advice", "Award and advice",
        "START HERE. Finds the cheapest award that follows the rules and says what to do about it: whether the data "
        "is sound, where supply risk sits, which rule or quote is worth negotiating. Returns a verdict, ranked "
        "findings with ready-to-quote say_to_user sentences, and spend per supplier. If no award is possible, it "
        "says which rule to move and how far.",
        _schema({"corrections": _CORRECTIONS_IN_FULL}),
    ),
    _tool(
        "solve_allocation", "Cheapest award",
        "The quantities: who gets how much of each part, at what landed price. `optimal` true means it is proven that "
        "no cheaper award follows the rules; otherwise gap_pct bounds what could still be saved. Use get_advice when "
        "the user wants to know what to do.",
        _schema({
            "max_cost": {"type": "number", "description": "A budget. Reports over_budget if the cheapest award exceeds it."},
            "changes": _CHANGES_IN_SHORT,
            "parts": {"type": "array", "items": {"type": "string"},
                      "description": f"Only list these parts. The whole event is still solved together. Without it, the first "
                                     f"{MOST_PARTS} are listed: use write_award for a complete list."},
        }),
    ),
    _tool(
        "explain_supplier", "Why this supplier?",
        "Answers 'why did X lose?' and 'what if we gave X more?'. Says whether a rule or the price kept them out, the "
        "quote at which they would start to win and how much they would then win, and the exact extra cost of giving "
        "them a set share.",
        _schema({
            **_WHO,
            "share_pct": {"type": "number", "exclusiveMinimum": 0, "maximum": 100,
                          "description": "Price giving them at least this % of the part."},
            "qty": {"type": "integer", "minimum": 1, "description": "Price giving them at least this many units."},
        }, "supplier", "part"),
    ),
    _tool(
        "price_targets", "Winning price per losing quote",
        "Answers 'what do I ask each supplier for?'. For every losing quote, the unit price below which it starts to "
        "win volume, closest first. Use it to prepare a negotiation round.",
        _schema({
            **{k: {**v, "description": v["description"] + " Optional filter."} for k, v in _WHO.items()},
            "limit": {"type": "integer", "minimum": 1, "description": "Most quotes to return. Default 25."},
        }),
    ),
    _tool(
        "analyze_sensitivity", "What each rule costs",
        "Answers 'which of our rules cost money?'. Loosens each rule the award is pressed against by one step, solves "
        "again and returns the exact saving, largest first. A saving of 0 means it is not worth raising. For what a "
        "rule costs in full, use compare_scenarios and set it to null.",
        _schema({"step": _STEP}),
    ),
    _tool(
        "compare_scenarios", "What if",
        "Answers 'what if?'. Solves each scenario in full and reports its cost against the event as it is, each "
        "supplier's share of units and of spend, which parts change hands, and kept_award_tco: what today's award would cost if you did not "
        "react. Use it for price changes, dropping a supplier, a new rule, or a rule set to null to see what it costs. "
        "The data itself is never changed. Set include_awards to see the quantities too.",
        _schema({"scenarios": _SCENARIOS,
                 "include_awards": {"type": "boolean", "description": "Also return each scenario's quantities."}},
                "scenarios"),
    ),
    _tool(
        "diagnose", "Why is no award possible?",
        "When the rules conflict, finds the single changes that would make an award possible, with the smallest amount "
        "each has to move. When the conflict is across parts, each also has the total cost of the award it allows, "
        "cheapest first. To test a rule the file does not have, such as a lead time limit, add it in corrections.",
        _schema({}),
    ),
    _tool(
        "find_exceptions", "Where to break a rule",
        "Answers 'how close can we get?' when a rule cannot hold on every part, and 'where would an exception pay?' when "
        "it can. Finds the cheapest award for each number of exceptions, starting with the fewest possible, and says "
        "which supplier would break the rule on which part. Set per to part when the user counts parts, such as 'six late "
        "items'. Put the rule itself in corrections. Use this instead of trying exceptions one by one.",
        _schema({"rules": {**_LIFTABLE, "description": f"The rules that may be broken. Left out: {', '.join(BUYERS_RULES)}. "
                                                      "Name only the rule the user asked about, so that no other is broken."},
                 "per": _PER,
                 "counts": {"type": "array", "items": {"type": "integer", "minimum": 0},
                            "description": "Price these numbers of exceptions. Left out: the fewest possible, and 1, 2, 4 "
                                           "and 8 more."}}),
    ),
    _tool(
        "validate_data", "Check the data",
        "Finds problems before anyone trusts a number: columns that were not recognised, capacity below demand, "
        "text on other sheets and in comments, one supplier spelled two ways, prices far from the others, minimum "
        "orders nobody can meet, parts without quotes. On status error, fix the data first. On warning, settle each "
        "one with corrections or with the user.",
        _schema({}, solves=False),
    ),
    _tool(
        "read_rules", "Read the rules back",
        "What the solver understood: demand and rules per part, each quote with its landed price after FX, freight "
        "and adjustments, limits per supplier, and quotes excluded by qualification with the reason. Quotes that corrections "
        "exclude are gone from the list, and excluded_by_corrections repeats those corrections. A missing key "
        "means no limit. Use it to confirm the rules with the user, and to see why a supplier is not considered.",
        _schema({}),
    ),
    _tool(
        "solve_multiperiod", "Plan across periods",
        "For data with a period column: how much to buy from whom in each period, buying ahead where a later period "
        "is short or dear. Includes holding cost. rules_not_applied lists rules this model leaves out: tell the user.",
        _schema({}),
    ),
    _tool(
        "solve_trace", "How the rules narrowed it down",
        "For each part and supplier, the range they could still win after each kind of rule. Use it to show which "
        "rule stopped a supplier from getting more. For the price side use explain_supplier.",
        _schema({"parts": {"type": "array", "items": {"type": "string"}, "description": "Only these parts."}}),
    ),
    _tool(
        "write_award", "Save the award as CSV",
        "Writes the complete award to a .csv file, one line per part and supplier with quantity and cost. Use it for "
        "any list of who gets what that has to be complete, instead of copying quantities out of a reply.",
        {
            "type": "object",
            "properties": {
                **_DATA, "corrections": _CORRECTIONS, "changes": _CHANGES_IN_SHORT,
                "exceptions": {
                    "type": "object",
                    "description": "Save an award from find_exceptions: the rules that may be broken, how many times, and per as "
                                   "it was there.",
                    "properties": {"rules": _LIFTABLE, "count": {"type": "integer", "minimum": 0}, "per": _PER},
                    "required": ["rules", "count"],
                    "additionalProperties": False,
                },
                "output_path": {"type": "string", "description": "Absolute path of the .csv file to write."},
                "overwrite": {"type": "boolean", "description": "Replace an award written earlier. Default false."},
                **_LIMITS,
            },
            "required": ["output_path"],
            "additionalProperties": False,
        },
        readOnlyHint=False,
    ),
    _tool(
        "write_report", "Write the decision up",
        "Writes one self-contained HTML file with the verdict, award, negotiation agenda, what-ifs and reasoning, "
        "stamped with the source file's checksum. Use it when the answer has to be sent, kept or defended. Needs a "
        "file, not rows.",
        {
            "type": "object",
            "properties": {
                "file": _DATA["file"],
                "corrections": _CORRECTIONS,
                "output_path": {"type": "string", "description": "Absolute path of the .html file to write."},
                "overwrite": {"type": "boolean", "description": "Replace the file if it exists. Default false."},
                "scenarios": _SCENARIOS,
                **_LIMITS,
            },
            "required": ["file", "output_path"],
            "additionalProperties": False,
        },
        readOnlyHint=False,
    ),
]
_SCHEMAS = {t["name"]: t["inputSchema"] for t in TOOLS}


class ToolError(P2CLPFDError):
    """A call the agent can correct."""


_solver: Optional[Solver] = None


def _load(args: dict) -> Solver:
    """
    The event the call names. Every call says which data it means, so an
    answer can never be about a file from three questions ago.
    """
    global _solver
    if _solver is None:
        _solver = Solver()
    given = [k for k in _DATA if args.get(k)]
    if len(given) != 1:
        raise ToolError("give the data as exactly one of: file, rows, csv_text"
                        + (f" (got {' and '.join(given)})" if given else ""))
    if given[0] == "file":
        _solver.load(allowed_path(args["file"]))
    elif given[0] == "rows":
        _solver.load_rows(args["rows"])
    else:
        _solver.load_text(args["csv_text"])
    if args.get("corrections"):
        _solver.correct(args["corrections"])
    _solver.time_limit = float(args.get("time_limit") or DEFAULT_TIME_LIMIT)
    _solver.set_award_grid(args.get("increment_pct"))
    return _solver


_NO_AWARD = {
    "status": "infeasible",
    "say_to_user": "No award satisfies every rule.",
    "next": "Call diagnose for the changes that would make one possible.",
}


def _cleaned(names: list) -> list:
    """Names as they were loaded, so that one copied from the file is found."""
    return [clean_name(str(n)) for n in names]


def _brief(award: dict, parts: Optional[list] = None) -> dict:
    """An award that fits in a conversation, with the proof in words."""
    listed = award["allocations"]
    if parts:
        parts = _cleaned(parts)
        listed = [a for a in listed if a["part"] in set(parts)]
        missing = set(parts) - {a["part"] for a in listed}
        if missing:
            raise ToolError(f"no such part: {', '.join(sorted(missing))}")
    if parts or len(listed) <= MOST_PARTS:
        return {**award, "allocations": listed, "proof": proof(award)}
    # First in the reply, so that nobody takes the list for all of it.
    hidden = len(listed) - MOST_PARTS
    return {"incomplete": f"Only {MOST_PARTS} of {len(listed)} parts are listed, so {hidden} are missing here. "
                          f"write_award saves all of them, and parts shows particular ones.",
            "parts_not_listed": hidden, **award, "allocations": listed[:MOST_PARTS], "proof": proof(award)}


_SAID = ("unread_text", "unread_sheet", "remarks", "price_basis")


def _get_advice(args: dict) -> dict:
    from .report import _award_summary

    full = _load(args).assess()
    out = dict(full["advice"])
    # Settled or not, what people wrote in the file belongs in the answer.
    said = [n["message"] if "text" not in n else f"{n['where']}: {n['text']}" for n in full["validation"]["issues"]
            if n["kind"] in _SAID and n["severity"] == "info"]
    if said:
        out["notes_in_file"] = said
    for finding in out["findings"]:
        if len(json.dumps(finding["detail"])) > 2000:
            finding["detail"] = {"omitted": "too long to list here"}
    if full["solution"]:
        summary = _award_summary(full["solution"])
        out.update(status="ok", proof=proof(full["solution"]), spend_by_supplier=summary["suppliers"][:MOST_PARTS])
        if full["solution"].get("rebates"):
            out["rebates"] = full["solution"]["rebates"]  # why the spend adds up to more than the total
        if any(f["kind"] in ("data_suspect", "data_unfit") for f in out["findings"]):
            out["proof"] += " That holds for the data as it was read, so settle the data findings first."
    else:
        out["status"] = "timed_out" if full["timed_out"] else "infeasible"
    return out


def _solve_allocation(args: dict) -> dict:
    solver = _load(args)
    award = solver.solve(args.get("max_cost"), changes=args.get("changes"))
    if award is not None:
        return _brief(award, args.get("parts"))
    if args.get("max_cost") is not None:
        cheapest = solver.solve(changes=args.get("changes"))
        if cheapest:
            return {"status": "over_budget", "cheapest_tco": cheapest["tco"],
                    "say_to_user": f"The cheapest legal award costs {money(cheapest['tco'])}, over the budget of "
                                   f"{money(args['max_cost'])}."}
    return dict(_NO_AWARD)


def _explain_supplier(args: dict) -> dict:
    from .cli import _render_why

    answer = _load(args).why(args["supplier"], args["part"], share_pct=args.get("share_pct"), qty=args.get("qty"))
    if answer["status"] == "infeasible":
        return dict(_NO_AWARD)
    out = {**answer, "say_to_user": " ".join(_render_why(answer, args["supplier"], args["part"]).split("\n")).strip()}
    if answer.get("winning_quote") and not answer.get("awarded"):
        out.update(_solver.at_winning_quote(args["supplier"], args["part"], answer["winning_quote"]))
    return out


def _price_targets(args: dict) -> dict:
    report = _load(args).targets(args.get("supplier"), args.get("part"), limit=args.get("limit", 25))
    if report["status"] != "ok":
        return dict(_NO_AWARD)
    if report["not_priced"]:
        report["next"] = (f"{report['not_priced']} quotes were not priced in the time allowed, so do not call this list "
                          f"complete. Name the supplier or part that matters.")
    if not all(t["exact"] for t in report["targets"]):
        report["exact_false_means"] = "They win at winning_quote. Time ran out, so a somewhat higher price may win too, " \
                                      "but winning_quote_below does not."
    return report


def _analyze_sensitivity(args: dict) -> dict:
    report = _load(args).sensitivity(args.get("step"))
    if report["status"] != "ok":
        return dict(_NO_AWARD)
    levers = report["negotiation_levers"]
    report["negotiation_levers"] = levers[:MOST_PARTS]
    report["worth_nothing"] = sum(1 for lever in levers if lever["savings"] == 0)
    del report["binding_constraints"]  # the same rules, without their price
    return report


def _compare_scenarios(args: dict) -> dict:
    base = [{"name": "as it is", "changes": []}]
    report = _load(args).compare_scenarios([*base, *args["scenarios"]], keep_award=True)
    asked = [None, *(s.get("changes") for s in args["scenarios"])]
    first = report["results"][0]
    for row, changes in zip(report["results"], asked):
        if row["status"] == "infeasible":
            row["say_to_user"] = no_award_because(_solver.why_not(changes))
            row["next"] = "For the ways out, call diagnose with this scenario's changes added to corrections."
        elif "allocations" in row:
            row["suppliers"] = _shares(row)
            if row is not first and "allocations" in first:
                row["moved"] = _moved(first, row)
    if args.get("include_awards"):
        report["results"] = [_brief(r) if "allocations" in r else r for r in report["results"]]
    else:
        report["results"] = [
            {k: v for k, v in r.items() if k not in ("allocations", "seconds") and (k != "rebates" or v)} for r in report["results"]
        ]
    return report


def _moved(before: dict, after: dict) -> dict:
    """Which parts change hands, the largest first."""
    was, now = ({(a["part"], s["supplier"]): s["qty"] for a in award["allocations"] for s in a["suppliers"]}
                for award in (before, after))
    parts: dict[str, dict] = {}
    for part, supplier in sorted({*was, *now}):
        change = now.get((part, supplier), 0) - was.get((part, supplier), 0)
        if change:
            parts.setdefault(part, {})[supplier] = change
    largest = sorted(parts.items(), key=lambda p: -max(p[1].values(), default=0))
    return {"parts": len(parts), "largest": [{"part": p, "units": u} for p, u in largest[:MOST_MOVES]]}


def _shares(award: dict) -> list[dict]:
    """Who ends up with how much, in units and in spend."""
    from .report import _award_summary

    rows = _award_summary(award)["suppliers"]
    volume = sum(r["qty"] for r in rows)
    return [{"supplier": r["supplier"], "units": r["qty"], "units_pct": share(r["qty"], volume),
             "spend": r["spend"], "spend_pct": r["share_pct"]} for r in rows[:MOST_PARTS]]


def _diagnose(args: dict) -> dict:
    report = _load(args).diagnose()
    groups = list(report.get("parts") or ([report] if "fixes" in report else []))
    if "fixes_for_all" in report:
        groups.append({"fixes": report["fixes_for_all"]})
        report["next"] = ("Every blocked part needs a fix, unless fixes_for_all has one that covers them. Add the ones the "
                          "user prefers to corrections and call diagnose again.")
    if "across_parts_too" in report:
        groups.append({"fixes": report["across_parts_too"]})
        report["say_to_user"] = ("Exceptions for the blocked parts are not enough: the limits across parts cannot hold "
                                 "either.")
        report["next"] = ("Offer fixes_for_all first, because each of those is enough alone. Otherwise the user needs a fix "
                          "for every blocked part and also one from across_parts_too, which may have to go further once "
                          "the exceptions are narrower. Add them to corrections and call diagnose again.")
    for group in groups:
        for row in group["fixes"]:
            row["say_to_user"] = fix(row) + (f", for a total of {money(row['tco'])}" if "tco" in row else "")
        if len(group["fixes"]) > MOST_FIXES:
            group["fixes_not_listed"] = len(group["fixes"]) - MOST_FIXES
            group["fixes"] = group["fixes"][:MOST_FIXES]
    if report["status"] == "feasible":
        report["say_to_user"] = "An award is possible, so nothing needs fixing."
    elif not report.get("complete", True):
        report["incomplete"] = ("Time ran out before every change was tried. The ones listed work, and others may too. Do not "
                                "say that no single change is enough.")
    return report


def _exception(award: dict) -> str:
    return (f"{award['part']} from {award['supplier']}, {units(award['qty'])} units: "
            f"{'; '.join(broken(b) for b in award['breaks'])}")


def _at_most(count: int, per: str) -> str:
    if per == "part":
        return f"exceptions on at most {count} part{'' if count == 1 else 's'}"
    return f"at most {count} exception{'' if count == 1 else 's'}"


def _proof_with_exceptions(award: dict, per: str) -> str:
    made = award["allowed"]
    most = "however many exceptions are made" if made is None else f"with {_at_most(made, per)}"
    return proof(award).replace("satisfies the rules", f"exists {most}")


def _find_exceptions(args: dict) -> dict:
    per = args.get("per", "award")
    report = _load(args).exceptions(args.get("rules"), counts=args.get("counts"), per=per)
    out: dict = {"status": report["status"], "rules_that_may_be_broken": report["rules"],
                 "counted_per": per, "fewest_possible": report["fewest"], "options": []}
    for award in report["options"]:
        made = award["awards_that_break_a_rule"]
        row = {"exceptions": award["exceptions"], "tco": award["tco"], "proof": _proof_with_exceptions(award, per),
               "where": [_exception(a) for a in made[:MOST_EXCEPTIONS]], "suppliers": _shares(award)}
        if len(made) > MOST_EXCEPTIONS:
            row["where_not_listed"] = len(made) - MOST_EXCEPTIONS
        out["options"].append(row)
    options = report["options"]
    if report["status"] == "infeasible":
        out["say_to_user"] = "No award is possible, however many exceptions are made to these rules."
        out["next"] = "Another rule stands in the way too. Call diagnose, or allow exceptions to more rules."
    elif not options:
        out["say_to_user"] = "No award was found in the time allowed, and none was ruled out."
    elif report["fewest"] is None:
        out["say_to_user"] = "The fewest exceptions possible were not proven in the time allowed. Fewer may be enough."
    elif report["fewest"]:
        fewest, several = report["fewest"], report["fewest"] > 1
        out["say_to_user"] = "The rule cannot hold everywhere. " + (
            f"At least {fewest} part{'s need' if several else ' needs'} an exception." if per == "part" else
            f"At least {fewest} exception{'s are' if several else ' is'} needed.")
    elif not options[-1]["exceptions"]:
        out["say_to_user"] = "No exception is needed, and none would save anything."
    if options and options[-1]["allowed"] is None and options[-1]["exceptions"]:
        out["last_option"] = "It has no limit on exceptions, so more would save nothing."
    if report["not_covered"]:
        out["not_covered"] = (f"The number of suppliers was kept on {listed(report['not_covered'], 5)}, where more than two "
                              f"are asked for.")
    if options:
        out["next"] = ("Let the user choose. write_award saves an option with exceptions set to the rules, its number of "
                       "exceptions and the same per.")
        out["counting"] = ("Each number counts parts with an exception, however many suppliers break the rule there."
                           if per == "part" else
                           "One supplier on one part is one exception, so a part with two such suppliers counts twice. If the "
                           "user counts parts, such as 'six late items', call this again with per set to part.")
    return out


def _solve_multiperiod(args: dict) -> dict:
    plan = _load(args).solve_multiperiod()
    return {**plan, "proof": proof(plan)} if plan else {
        "status": "infeasible",
        "say_to_user": "No plan covers demand in every period, even buying ahead.",
    }


def _solve_trace(args: dict) -> dict:
    trace = _load(args).solve_trace()
    wanted = set(_cleaned(args.get("parts") or []) or trace["parts"][:MOST_PARTS])
    for phase in trace["phases"]:
        phase["vars"] = [v for v in phase["vars"] if v["part"] in wanted]
    return trace


def _read_rules(args: dict) -> dict:
    rules = _load(args).rules()
    # A quote that a correction takes out is gone before qualification, so excluded does not list it.
    out = [c for c in args.get("corrections") or [] if c.get("exclude")]
    return {**rules, "excluded_by_corrections": out} if out else rules


def _write_award(args: dict) -> dict:
    from .report import award_csv

    path = allowed_path(args["output_path"], write=True, kinds=(".csv",))
    if os.path.exists(path) and not args.get("overwrite"):
        raise ToolError(f"{path} already exists. Choose another name, or pass overwrite if the user agrees.")
    wanted = args.get("exceptions")
    per = (wanted or {}).get("per", "award")
    if wanted:
        report = _load(args).exceptions(wanted["rules"], counts=[wanted["count"]], per=per,
                                        changes=args.get("changes"))
        # Other numbers come back too, such as the fewest that allow an award.
        award = max((o for o in report["options"] if o["exceptions"] <= wanted["count"]),
                    key=lambda o: o["exceptions"], default=None)
        if award is None and report["options"]:
            return {"status": "infeasible", "fewest_possible": report["fewest"],
                    "say_to_user": f"No award was found with {_at_most(wanted['count'], per)}, so nothing was saved."}
    else:
        award = _load(args).solve(changes=args.get("changes"))
    if award is None:
        return dict(_NO_AWARD)
    said: dict = {"exceptions": [_exception(a) for a in award["awards_that_break_a_rule"]]} if wanted else {}
    write_whole(path, award_csv(award))
    back = sum(r["saving"] for r in award.get("rebates", []))
    said |= {"before_rebates": f"The lines in the file add up to {money(award['tco'] + back)}. Rebates of {money(back)} come "
                              f"off that. Tell the user, because the file does not show them."} if back else {}
    return {**said, "status": "ok", "written_to": path, "tco": award["tco"], "optimal": award["optimal"],
            "proof": _proof_with_exceptions(award, per) if wanted else proof(award),
            "parts": len(award["allocations"]), "lines": sum(len(a["suppliers"]) for a in award["allocations"]),
            "suppliers": _shares(award)}


def _write_report(args: dict) -> dict:
    from . import report

    path = allowed_path(args["output_path"], write=True)
    if os.path.exists(path) and not args.get("overwrite"):
        raise ToolError(f"{path} already exists. Choose another name, or pass overwrite if the user agrees.")
    scenarios = [{"name": "as it is", "changes": []}, *args["scenarios"]] if args.get("scenarios") else None
    payload = report.build(_load(args), args["file"], scenarios=scenarios)
    write_whole(path, report.render_html(payload))
    return {
        "status": "ok", "written_to": path, "tco": payload["tco"], "verdict": payload["verdict"],
        "source_sha256": payload["source"]["sha256"],
        "say_to_user": f"The full write-up is at {path}. It opens in any browser and prints to PDF.",
    }


_HANDLERS: dict[str, Callable[[dict], dict]] = {
    "get_advice": _get_advice,
    "solve_allocation": _solve_allocation,
    "explain_supplier": _explain_supplier,
    "price_targets": _price_targets,
    "analyze_sensitivity": _analyze_sensitivity,
    "compare_scenarios": _compare_scenarios,
    "diagnose": _diagnose,
    "find_exceptions": _find_exceptions,
    "validate_data": lambda args: _load(args).validate(),
    "read_rules": _read_rules,
    "solve_multiperiod": _solve_multiperiod,
    "solve_trace": _solve_trace,
    "write_award": _write_award,
    "write_report": _write_report,
}

# ── the column reference ──────────────────────────────────────────────────

_SCOPES = {
    "key": "names the quote", "pair": "this supplier on this part", "part": "the part", "supplier": "the supplier, everywhere",
    "region": "the supplier's region", "route": "the supplier's route", "group": "the group the supplier is in",
    "event": "everyone", "period": "the row", "offer": "the supplier's bundle",
}


def column_reference() -> str:
    """The columns as Markdown, generated from what the loader accepts."""
    lines = [
        "# P2CLPFD columns", "",
        "One row per supplier and part. Only part, supplier, demand and unit_cost are needed. An empty cell means "
        "no limit. Capitals, spaces and underscores in headings do not matter.", "",
        "| Column | Applies to | Meaning | Also read as |", "|---|---|---|---|",
    ]
    lines += [
        f"| {name} | {_SCOPES[c.scope]} | {c.help} | {', '.join(c.aliases) or ''} |" for name, c in COLUMNS.items()
    ]
    lines += [
        "", "Landed unit cost is unit_cost x fx_rate + logistics_cost + noncost_adj. The solver minimises landed cost "
        "plus one-off charges, less rebates.", "",
        "```csv", "part,supplier,demand,unit_cost,capacity,dual_source", "valve,acme,250,13.50,150,yes",
        "valve,borex,250,14.20,,", "```", "",
    ]
    return "\n".join(lines)


_RESOURCES = [{
    "uri": SCHEMA_URI, "name": "columns", "title": "Input columns", "mimeType": "text/markdown",
    "description": "Every column a quote file or a rows argument can have. Read it before building or fixing one.",
}]

# ── JSON-RPC ──────────────────────────────────────────────────────────────


class _RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None) -> None:
        super().__init__(message)
        self.body = {"code": code, "message": message, **({"data": data} if data is not None else {})}


def _call(params: dict) -> dict:
    name, args = params.get("name"), params.get("arguments") or {}
    if name not in _HANDLERS:
        raise _RpcError(-32602, f"Unknown tool: {name}")
    # What the agent got wrong comes back as a result it can read and act on,
    # not as a protocol failure.
    try:
        if not isinstance(args, dict):
            raise ToolError("arguments must be an object")
        if "csv_path" in args:  # what this argument was called before 1.0
            args = {**args, "file": args["csv_path"]}
            del args["csv_path"]
        schema = _SCHEMAS[name]
        unknown = sorted(set(args) - set(schema["properties"]))
        missing = [k for k in schema["required"] if args.get(k) in (None, "", [])]
        if unknown:
            raise ToolError(f"{name} has no argument {unknown[0]!r}. It takes: {', '.join(schema['properties'])}")
        if missing:
            raise ToolError(f"{name} needs {' and '.join(missing)}")
        payload = _HANDLERS[name](args)
        if name not in ("get_advice", "validate_data"):  # they report the data themselves
            warnings = _solver.data_warnings() if _solver else []
            if warnings:
                payload = {**payload, "data_warnings": warnings[:MOST_FIXES]}
    except (P2CLPFDError, OSError, TypeError, ValueError) as exc:
        return {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True}
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return {"content": [{"type": "text", "text": text}], "structuredContent": payload, "isError": False}


def _initialize(params: dict) -> dict:
    asked = params.get("protocolVersion")
    return {
        "protocolVersion": asked if asked in LEGACY else LEGACY[0],
        "capabilities": CAPABILITIES, "serverInfo": INFO, "instructions": INSTRUCTIONS,
    }


def _read_resource(params: dict) -> dict:
    if params.get("uri") != SCHEMA_URI:
        raise _RpcError(-32602, f"Unknown resource: {params.get('uri')}")
    return {"contents": [{"uri": SCHEMA_URI, "mimeType": "text/markdown", "text": column_reference()}]}


_METHODS: dict[str, Callable[[dict], dict]] = {
    "initialize": _initialize,
    "ping": lambda _params: {},
    "server/discover": lambda _params: {
        "supportedVersions": [MODERN, *LEGACY], "capabilities": CAPABILITIES, "instructions": INSTRUCTIONS,
    },
    "tools/list": lambda _params: {"tools": TOOLS},
    "tools/call": _call,
    "resources/list": lambda _params: {"resources": _RESOURCES},
    "resources/templates/list": lambda _params: {"resourceTemplates": []},
    "resources/read": _read_resource,
}
_CACHEABLE = {"server/discover", "tools/list", "resources/list", "resources/templates/list", "resources/read"}


def handle(message: Any) -> Optional[dict]:
    """Answer one JSON-RPC message. None when it needs no answer."""
    if not isinstance(message, dict) or not isinstance(message.get("method"), str):
        if isinstance(message, dict) and ("result" in message or "error" in message):
            return None  # a reply to something this server never asks
        return _reply(None, error={"code": -32600, "message": "Invalid request"})
    if "id" not in message:
        return None  # a notification
    method, params = message["method"], message.get("params") or {}
    try:
        if not isinstance(params, dict):
            raise _RpcError(-32602, "params must be an object")
        version = (params.get("_meta") or {}).get(_META + "protocolVersion")
        if version is not None and version != MODERN and version not in LEGACY:
            raise _RpcError(-32022, "Unsupported protocol version",
                            {"supported": [MODERN, *LEGACY], "requested": version})
        if method not in _METHODS:
            raise _RpcError(-32601, f"Method not found: {method}")
        result = _METHODS[method](params)
        if version == MODERN or method == "server/discover":
            result = {"resultType": "complete", **result, "_meta": {_META + "serverInfo": INFO}}
            if method in _CACHEABLE:
                result.update(ttlMs=3_600_000, cacheScope="public")
        return _reply(message["id"], result=result)
    except _RpcError as exc:
        return _reply(message["id"], error=exc.body)
    except Exception as exc:  # a bug here must not take the session down
        return _reply(message["id"], error={"code": -32603, "message": f"{type(exc).__name__}: {exc}"})


def _reply(msg_id: Any, **body: Any) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, **body}


def serve() -> None:
    """Answer requests on stdin until it closes."""
    for stream in (sys.stdin, sys.stdout):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace", newline="\n")
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except (ValueError, RecursionError) as exc:
            answer: Optional[dict] = _reply(None, error={"code": -32700, "message": f"Parse error: {exc}"})
        else:
            answer = handle(message)
        if answer is not None:
            sys.stdout.write(json.dumps(answer, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    serve()
