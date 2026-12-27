"""
The command line.

    p2clpfd quotes.csv                       the award and what to do about it
    p2clpfd solve quotes.csv                 just the award
    p2clpfd why quotes.csv TI ABC            why did TI (not) win ABC?
    p2clpfd targets quotes.csv               what would each loser have to quote?
    p2clpfd sensitivity quotes.csv           which rules cost money?
    p2clpfd whatif quotes.csv "supplier=TI unit_cost=+10%"
    p2clpfd diagnose quotes.csv              no award possible: what would fix it?
    p2clpfd exceptions quotes.csv            where would breaking a rule cost least?
    p2clpfd report quotes.csv -o award.html  the decision as a document
    p2clpfd verify award.html quotes.csv     does a saved award still hold?
    p2clpfd mcp                              the same, for agents

Everything takes --json, and - instead of a file reads CSV from stdin.

Exit codes:
    0  answered
    1  no award is possible, or validate found an error
    2  bad usage, unreadable input, or SWI-Prolog is missing
    3  the time limit passed before any award was found
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
from pathlib import Path
from typing import Any, Optional

from . import __version__
from .errors import DataError, EngineError, SolveTimeout, SwiPrologNotFound
from .safety import printable, write_whole
from .solver import BUYERS_RULES, DEFAULT_TIME_LIMIT, LIFTABLE, Solver
from .text import broken, fix, left_out, limit, listed, money, no_fix, percent, price, proof, rule_name, units

EXIT_OK = 0
EXIT_NO_ANSWER = 1
EXIT_BAD_INPUT = 2
EXIT_TIMEOUT = 3

# ── presentation ──────────────────────────────────────────────────────────


def _table(rows: list[list[str]], headers: list[str]) -> str:
    """Render a left-aligned table, numeric-looking columns right-aligned."""
    if not rows:
        return "  (none)"
    widths = [len(h) for h in headers]
    for row in rows:
        for i, cell in enumerate(row):
            widths[i] = max(widths[i], len(str(cell)))

    def is_num(col: int) -> bool:
        return all(
            str(r[col]).replace(",", "").replace("-", "").replace(".", "").isdigit()
            for r in rows
            if str(r[col]).strip()
        )

    numeric = [is_num(i) for i in range(len(headers))]

    def fmt(cells: list[str]) -> str:
        out = []
        for i, cell in enumerate(cells):
            out.append(
                str(cell).rjust(widths[i]) if numeric[i] else str(cell).ljust(widths[i])
            )
        return "  " + "  ".join(out).rstrip()

    lines = [fmt(headers), "  " + "  ".join("-" * w for w in widths)]
    lines.extend(fmt([str(c) for c in row]) for row in rows)
    return "\n".join(lines)


def _heading(text: str) -> str:
    return f"\n{text}\n{'=' * len(text)}"


def _signed(value: float) -> str:
    return ("+" if value >= 0 else "-") + money(abs(value))


def _out(text: str) -> None:
    text = printable(text)
    sys.stdout.write(text if text.endswith("\n") else text + "\n")


def _show(args: argparse.Namespace, payload: Any, text: str) -> None:
    """The same answer, as JSON for a program or as text for a person."""
    # advise and validate have these among their findings.
    doubts = [] if getattr(args, "func", None) in (cmd_advise, cmd_validate) else getattr(args, "doubts", [])
    if doubts:
        payload = {**payload, "data_warnings": doubts}
        text += ("\n\nCheck the data before you use this:\n" + "\n".join(f"  - {d}" for d in doubts)
                 + "\nCorrect it with --fix, or see p2clpfd validate.")
    _out(json.dumps(payload, indent=2, ensure_ascii=False) if args.json else text)


def _load(args: argparse.Namespace) -> Solver:
    solver = Solver(time_limit=getattr(args, "time_limit", DEFAULT_TIME_LIMIT))
    if args.file == "-":
        solver.load_text(sys.stdin.read())
    else:
        solver.load(args.file, sheet=args.sheet)
    if args.fix:
        solver.correct(args.fix)
    if getattr(args, "increment", None):
        solver.set_award_grid(args.increment)
    args.doubts = solver.data_warnings()
    return solver


# ── rendering ─────────────────────────────────────────────────────────────


def _render_award(award: dict, grid: dict) -> str:
    out = [_heading(f"Award: total cost {money(award['tco'])}")]
    for part in award["allocations"]:
        rows = [
            [s["supplier"], units(s["qty"]), price(s["unit_cost"]), money(s["subtotal"]),
             money(s["fixed_cost"]) if s["fixed_cost"] else "", s.get("bundle", "")]
            for s in part["suppliers"]
        ]
        headers = ["supplier", "qty", "unit", "subtotal", "one-off", "bundle"]
        shown = [i for i in range(len(headers)) if i < 4 or any(row[i] for row in rows)]
        rows, headers = [[row[i] for i in shown] for row in rows], [headers[i] for i in shown]
        out += [f"\n{part['part']}", _table(rows, headers)]
    for rebate in award.get("rebates", []):
        out.append(f"\n{rebate['supplier']}'s {percent(rebate['pct'])} rebate is earned: -{money(rebate['saving'])}")
    steps = set(grid["per_part"].values()) | ({grid["requested"]} if grid["requested"] else set())
    claim = proof(award)
    if steps:
        claim += f" Awards are limited to steps of {'/'.join(percent(s) for s in sorted(steps))}."
    out.append(f"\n{claim} ({award['seconds']:.2f}s)")
    return "\n".join(out)


_MARKS = {"critical": "!!", "warning": " !", "opportunity": " +", "info": "  "}


def _render_advice(advice: dict) -> str:
    lines = [_heading("Verdict"), advice["verdict"]]
    if advice["findings"]:
        lines.append(_heading("What to look at"))
        lines += [f"{_MARKS.get(f['severity'], '  ')} {f['say_to_user']}" for f in advice["findings"]]
    return "\n".join(lines)


def _render_validation(report: dict) -> str:
    headline = {
        "ok": "the data is fit to decide on.",
        "warning": "usable, but something looks unintended.",
        "error": "do not trust a result until this is fixed.",
    }[report["status"]]
    lines = [_heading(f"Data check: {headline}")]
    lines += [f"  [{i['severity']}] {i['message']}" for i in report["issues"]] or ["  No issues found."]
    return "\n".join(lines)


def _render_sensitivity(report: dict) -> str:
    out = [_heading(f"Where to negotiate: the award costs {money(report['tco'])}")]
    rows = [
        [rule_name(r), limit(r["constraint"], r["limit"]), limit(r["constraint"], r["relaxed_limit"]), money(r["savings"])]
        for r in report["negotiation_levers"] if r["savings"] > 0
    ]
    if rows:
        out.append(_table(rows, ["rule", "now", "move to", "saves"]))
    else:
        out.append("  No rule is costing you money. Savings have to come from better prices:\n  see p2clpfd targets.")
    idle = [rule_name(r) for r in report["negotiation_levers"] if r["savings"] == 0]
    if idle:
        out.append(f"\nNot worth a call, since moving them saves nothing: {listed(idle, 8)}.")
    if report["not_priced"]:
        out.append(f"\n{report['not_priced']} more rules were not priced in the time allowed. Raise --time-limit to include them.")
    return "\n".join(out)


def _wins_below(target: dict) -> str:
    known, most = price(target["winning_quote"]), price(target.get("winning_quote_below", target["winning_quote"]))
    return known if target["exact"] or known == most else f"{known} to {most}"


def _render_targets(report: dict) -> str:
    out = [_heading("What each losing quote would have to become")]
    rows = [
        [t["supplier"], t["part"], price(t["quoted_price"]),
         _wins_below(t) if t["winning_quote"] > 0 else "no price wins",
         percent(t["gap_pct"])]
        for t in report["targets"]
    ]
    out.append(_table(rows, ["supplier", "part", "quoted", "wins below", "gap"]))
    if report["not_priced"]:
        out.append(f"\n{report['not_priced']} more quotes were not priced in the time allowed. Name a supplier or part "
                   f"to price those first.")
    if not all(t["exact"] for t in report["targets"]):
        out.append("\nWhere two prices are given, time ran out: the first one wins and the second one does not.")
    return "\n".join(out)


def _render_why(answer: dict, supplier: str, part: str) -> str:
    status = answer["status"]
    if status == "no_quote":
        return f"\n{supplier} did not quote on {part}."
    if status == "disqualified":
        return f"\n{supplier} is ruled out on {part} before price: {'; '.join(answer['reasons'])}."
    if status == "own_rules":
        return (f"\n{supplier} can never be used on {part}: their smallest order is {units(answer['min_qty'])}, "
                f"but the most they may win is {units(answer['max_qty'])}.")
    if status == "infeasible":
        return "\nNo award is possible at all. Run p2clpfd diagnose."
    if status == "unknown":
        raise SolveTimeout("no award was found in the time allowed")
    won, demand = answer["awarded"], answer["demand"]
    lines = [f"\n{supplier} wins {units(won)} of {units(demand)} {part}." if won
             else f"\n{supplier} wins none of {part}."]
    if "winning_quote" in answer:
        if answer["winning_quote"] > 0:
            lines.append(f"They quoted {price(answer['quoted_price'])}. Below {price(answer['winning_quote'])} "
                         f"they would start to win.")
        else:
            lines.append(f"They quoted {price(answer['quoted_price'])}, and no price above zero would win.")
        if not answer.get("exact", True) and answer["winning_quote"] > 0:
            lines.append(f"Time ran out, so a somewhat higher price may win too, but not "
                         f"{price(answer['winning_quote_below'])}.")
    elif answer.get("undecided"):
        lines.append("The price that would win was not found in the time allowed.")
    asked = answer.get("asked")
    if answer.get("impossible"):
        lines.append(f"Giving them {units(asked)} would break another rule.")
    elif "extra_cost" in answer:
        extra = answer["extra_cost"]
        lines.append(f"Giving them at least {units(asked)} would cost "
                     + (f"{money(extra)} more, {money(answer['forced_tco'])} in total." if extra else "nothing extra."))
    elif asked and asked > answer["max_qty"]:
        lines.append(f"They can take at most {units(answer['max_qty'])}, so {units(asked)} is not possible.")
    return "\n".join(lines)


def _render_diagnosis(report: dict) -> str:
    if report["status"] == "feasible":
        return "\nAn award is possible. Nothing needs fixing."
    if report["status"] == "portfolio_blocked":
        groups = [("Every part can be sourced alone, but the limits across parts cannot all hold.", report["fixes"])]
    else:
        groups = [(f"{p['part']} cannot be sourced: it needs {units(p['demand'])}.", p["fixes"]) for p in report["parts"]]
    out = [_heading("No award is possible")]
    for title, fixes in groups:
        out.append(f"\n{title}")
        if fixes:
            out.append("Any one of these is enough:" if len(fixes) > 1 else "This is enough:")
            out += [f"  - {fix(f)}" + (f", for a total of {money(f['tco'])}" if "tco" in f else "") for f in fixes]
        else:
            out.append(no_fix(report))
    if report.get("fixes_for_all"):
        out.append("\nFor the whole event, any one of these is enough:")
        out += [f"  - {fix(f)}, for a total of {money(f['tco'])}" for f in report["fixes_for_all"]]
    if "across_parts_too" in report:
        out.append("\nExceptions for the blocked parts are not enough: the limits across parts cannot hold either.")
        if report["across_parts_too"]:
            out.append("With those exceptions, one of these is needed as well, or more of it:")
            out += [f"  - {fix(f)}" for f in report["across_parts_too"]]
    hidden = report.get("blocked_parts", 0) - len(report.get("parts", []))
    if hidden > 0:
        out.append(f"\n{hidden} more parts are blocked too.")
    if any(fixes for _, fixes in groups) and not report["complete"]:
        out.append("\nTime ran out before every change was tried, so there may be more, and smaller ones.")
    if any(
            f["constraint"] in ("max_lead_time", "min_otif", "required_cert", "min_suppliers")
            for _, fixes in groups for f in fixes):
        out.append("\nTo keep the rules and break them in as few places as possible, run p2clpfd exceptions.")
    return "\n".join(out)


#: Exceptions listed for one award before the rest is only counted.
_MOST_EXCEPTIONS = 12


def _render_exceptions(report: dict) -> str:
    options, rules = report["options"], listed(report["rules"], 10)
    of_parts = report["per"] == "part"
    out = [_heading(f"Exceptions to {rules}" + (", counted by part" if of_parts else ""))]
    if report["status"] == "infeasible":
        out.append("\nNo award is possible, however many exceptions are made. Other rules conflict too: run p2clpfd diagnose.")
        return "\n".join(out)
    if options and not options[-1]["exceptions"] and report["complete"]:
        out.append(f"\nNo exception is needed, and none would save anything. Total: {money(options[-1]['tco'])}.")
    else:
        if report["fewest"]:
            out.append(f"\nNo award keeps every rule. The fewest exceptions that allow one: {report['fewest']}{' (parts)' * of_parts}.")
        elif report["fewest"] is None:
            out.append("\nTime ran out before the fewest exceptions were proven. More time may find an award with fewer.")
        rows, before = [], None
        for o in options:
            rows.append([units(o["exceptions"]), money(o["tco"]), "" if before is None else money(before - o["tco"]),
                         "" if o["optimal"] else f"at most {percent(o['gap_pct'])} above the cheapest"])
            before = o["tco"]
        unproven = any(r[3] for r in rows)
        out += ["", _table(rows if unproven else [r[:3] for r in rows],
                          ["parts" if of_parts else "exceptions", "cheapest total", "saves", *(["proof"] if unproven else [])])]
        if options and options[-1]["allowed"] is None:
            out.append("\nThe last line has no limit on exceptions: more would save nothing.")
        for o in options:
            made = o["awards_that_break_a_rule"]
            if made and (len(made) <= _MOST_EXCEPTIONS or o is options[0]):
                out.append(f"\nWith {o['exceptions']}{' part' * of_parts}{'s' * (of_parts and o['exceptions'] != 1)}:")
                out += [f"  - {a['part']} from {a['supplier']}, {units(a['qty'])} units: "
                        f"{'; '.join(broken(b) for b in a['breaks'])}" for a in made[:_MOST_EXCEPTIONS]]
                if len(made) > _MOST_EXCEPTIONS:
                    out.append(f"  and {len(made) - _MOST_EXCEPTIONS} more, all in --json")
    if report["not_covered"]:
        out.append(f"\nNo exceptions to the number of suppliers were tried on {listed(report['not_covered'], 5)}: "
                   "more than two are asked for there.")
    return "\n".join(out)


def _render_scenarios(report: dict) -> str:
    deltas = {d["name"]: d for d in report["deltas"]}
    rows, notes = [], []
    for r in report["results"]:
        d = deltas.get(r["name"])
        rows.append([
            r["name"], money(r["tco"]) if r["tco"] is not None else r["status"],
            _signed(d["delta"]) if d else "", f"{d['pct']:+g}%" if d else "",
        ])
        if "note" in r:
            notes.append(f"\n{r['name']}: {r['note']}")
    return "\n".join([_heading("What if"), _table(rows, ["scenario", "cost", "change", ""]), *notes])


def _render_plan(plan: dict) -> str:
    rows = [
        [row["period"], row["part"], units(row["demand"]),
         ", ".join(f"{s['supplier']} {units(s['qty'])}" for s in row["suppliers"]) or "-", units(row["end_inventory"])]
        for row in plan["plan"]
    ]
    out = [_heading(f"Plan: total cost {money(plan['tco'])}"),
           _table(rows, ["period", "part", "need", "buy", "carried"]), f"\n{proof(plan)}"]
    if plan["rules_not_applied"]:
        names = [n.replace("_", " ") for n in plan["rules_not_applied"]]
        out.append(f"Planning over time does not apply these rules in your file: {listed(names, 9)}.")
    return "\n".join(out)


_RESULTS = {"passed": "ok  ", "failed": "FAIL", "skipped": "  - "}


def _render_verify(result: dict) -> str:
    headline = "The award holds" if result["status"] == "ok" else "The award does NOT hold"
    out = [_heading(headline)]
    out += [f"  {_RESULTS[c['result']]}  {c['name']}: {c['message']}" for c in result["checks"]]
    out.append(f"\nRecorded in the report: total cost {money(result['tco'])}, made {result['generated_at']} with "
               f"P2CLPFD {result['version']}.")
    if result["award_step"]:
        out.append(f"Awards were limited to steps of {percent(result['award_step'])}, which can cost more than a free split.")
    if result["corrections"]:
        out.append("The report changed the file's data before solving. These changes are applied here too:")
        out += [f"  - {c if isinstance(c, str) else json.dumps(c, ensure_ascii=False)}" for c in result["corrections"]]
    if result["left_out"]:
        out.append(left_out(result).strip())
    out.append("Compare it with the document you were given, whose text could have been edited.")
    rows = [[a["part"], s["supplier"], units(s["qty"]), price(s["unit_cost"])]
            for a in result["allocations"] for s in a["suppliers"]]
    return "\n".join([*out, "", _table(rows, ["part", "supplier", "qty", "unit"])])


def _render_trace(trace: dict) -> str:
    from .report import summarize_trace

    out = []
    for phase in (summarize_trace(trace) or {"phases": []})["phases"]:
        out += [_heading(phase["label"]), phase["explanation"]]
        rows = [[v["supplier"], v["part"], v["was"], v["now"]] for v in phase["changed"]]
        out.append(_table(rows, ["supplier", "part", "could have been", "now"]))
    return "\n".join(out)


def _quote_limits(q: dict) -> str:
    """One quote's rules as a short phrase list; '-' when it has none."""
    bits = []
    if not q.get("qualified", True):
        why = "; ".join(q.get("excluded_because") or []) or "fails a qualification gate"
        bits.append(f"EXCLUDED: {why}")
    for tier in q.get("price_tiers") or []:
        bits.append(f"{price(tier['unit_cost'])} from {units(max(1, tier['from']))}")
    landed = q.get("landed_unit_cost")
    if landed is not None and landed != q.get("unit_cost") and not q.get("price_tiers"):
        bits.append(f"{price(landed)} landed")
    if "capacity" in q:
        bits.append(f"capacity {money(q['capacity'])}")
    if "moq" in q:
        bits.append(f"min order {money(q['moq'])}")
    lo, hi = q.get("share_min_pct"), q.get("share_max_pct")
    if lo is not None and hi is not None:
        bits.append(f"{lo}–{hi}% of the part")
    elif lo is not None:
        bits.append(f"at least {lo}% of the part")
    elif hi is not None:
        bits.append(f"at most {hi}% of the part")
    if "fixed_cost" in q:
        bits.append(f"one-off {money(q['fixed_cost'])} if awarded")
    if "lead_time_days" in q:
        bits.append(f"lead time {q['lead_time_days']}d")
    return ", ".join(bits) or "-"


def _supplier_rules(s: dict) -> list:
    out = []
    if "global_capacity" in s:
        out.append(f"can make {money(s['global_capacity'])} in total across parts")
    if "max_share_of_total_pct" in s:
        out.append(f"at most {s['max_share_of_total_pct']}% of total volume")
    if "max_share_of_spend_pct" in s:
        out.append(f"at most {s['max_share_of_spend_pct']}% of the award's spend")
    if "spend_cap" in s:
        out.append(f"paid at most {money(s['spend_cap'])} in total")
    if "min_total_award" in s:
        out.append(f"wins nothing, or at least {money(s['min_total_award'])} in total")
    if "group" in s:
        out.append(f"in group {s['group']}")
    if "rebate" in s:
        r = s["rebate"]
        out.append(f"{r['pct']}% back on all its spend from "
                   f"{money(r['threshold'])} units")
    for r in s.get("rebates", []):
        out.append(f"{r['pct']}% back on all its spend from {money(r['from'])}" + (" units" if r["basis"] == "units" else " spent"))
    for b in s.get("bundles", []):
        inside = [f"{p['part']} at {price(p['unit_cost'])}"
                  + (f" plus {money(p['fixed_cost'])} one-off" if p.get("fixed_cost") else "")
                  + f" (from {units(p['min_qty'])})" for p in b["parts"]]
        out.append(f"bundle {b['bundle']}, all or nothing: {listed(inside, 20)}")
    if "otif_pct" in s:
        out.append(f"on-time delivery {s['otif_pct']}%")
    if "region" in s:
        extra = []
        if "fx_rate_pct" in s:
            extra.append(f"FX {s['fx_rate_pct']}%")
        if "logistics_per_unit" in s:
            extra.append(f"freight {price(s['logistics_per_unit'])}/unit")
        out.append(f"region {s['region']}" + (f" ({', '.join(extra)})" if extra else ""))
    if s.get("noncost_adjustment"):
        adj = s["noncost_adjustment"]
        out.append(f"{'+' if adj > 0 else ''}{price(adj)}/unit non-cost adjustment")
    if s.get("certifications"):
        out.append("certified " + ", ".join(s["certifications"]))
    if "route" in s:
        out.append(f"ships via {s['route']}")
    return out


def _render_rules(rules: dict, path: str) -> str:
    title = f"Rules as the solver reads them: {os.path.basename(path)}"
    lines = ["", title, "=" * len(title)]
    for part in rules.get("parts", []):
        lines += ["", f"{part['part']}: buy {money(part['demand'])}"]
        n = part.get("min_suppliers", 0)
        count = []
        if n:
            count.append(f"at least {n} supplier{'s' if n != 1 else ''}"
                         + (" (dual sourcing)" if part.get("dual_source") else ""))
        if "max_suppliers" in part:
            count.append(f"at most {part['max_suppliers']}")
        if count:
            lines.append("  " + ", ".join(count))
        if "award_step_pct" in part:
            lines.append(f"  awards in {part['award_step_pct']}% steps, "
                         f"rounded to whole units")
        if "max_lead_time_days" in part:
            lines.append(f"  lead time at most {part['max_lead_time_days']} days")
        if part.get("required_certifications"):
            lines.append("  suppliers must hold "
                         + ", ".join(part["required_certifications"]))
        rows = [
            [q["supplier"],
             price(q["unit_cost"]) if "unit_cost" in q else "tiered",
             _quote_limits(q)]
            for q in part.get("quotes", [])
        ]
        lines.append(_table(rows, ["supplier", "price", "rules"]))

    supplier_lines = [
        f"  {s['supplier']}: " + "; ".join(_supplier_rules(s))
        for s in rules.get("suppliers", []) if _supplier_rules(s)
    ]
    if supplier_lines:
        lines += ["", "Across all parts"] + supplier_lines

    port = rules.get("portfolio") or {}
    portfolio = []
    if "min_otif_pct" in port:
        portfolio.append(f"every supplier needs on-time delivery of at least "
                         f"{port['min_otif_pct']}%")
    if port.get("required_certifications"):
        portfolio.append("every supplier must hold "
                         + ", ".join(port["required_certifications"]))
    for r in port.get("route_capacity") or []:
        portfolio.append(f"route {r['route']} carries at most {money(r['capacity'])}")
    for r in port.get("route_share_cap") or []:
        portfolio.append(f"route {r['route']} carries at most {r['max_pct']}% of volume")
    if "max_total_suppliers" in port:
        portfolio.append(f"at most {port['max_total_suppliers']} suppliers in the whole award")
    for g in port.get("groups") or []:
        bounds = [f"{word} {g[key]}%" for word, key in (("at least", "min_share_of_spend_pct"), ("at most", "max_share_of_spend_pct"))
                  if key in g]
        if bounds:
            portfolio.append(f"group {g['group']} ({listed(g['suppliers'], 5)}) gets {' and '.join(bounds)} of the spend")
    if portfolio:
        lines += ["", "Portfolio"] + [f"  {p}" for p in portfolio]

    lines += ["", "Anything not listed has no limit."]
    return "\n".join(lines)


# ── commands ──────────────────────────────────────────────────────────────


_NO_AWARD = "\nNo award satisfies every rule. Run p2clpfd diagnose to see what would fix it."


def cmd_solve(args: argparse.Namespace) -> int:
    solver = _load(args)
    award = solver.solve(max_cost=args.max_cost)
    if award is None:
        over = args.max_cost is not None and solver.solve() is not None
        _show(args, {"status": "over_budget" if over else "infeasible", "tco": None, "allocations": []},
              f"\nNo award costs {money(args.max_cost)} or less." if over else _NO_AWARD)
        return EXIT_NO_ANSWER
    if args.output:
        from .report import award_csv

        try:
            write_whole(args.output, award_csv(award))
        except OSError as exc:
            raise DataError(f"could not write {args.output}: {exc}") from None
    _show(args, award, _render_award(award, solver.award_grid) + (f"\n\nwrote {args.output}" if args.output else ""))
    return EXIT_OK


def cmd_advise(args: argparse.Namespace) -> int:
    solver = _load(args)
    full = solver.assess(args.step)
    advice, award = full["advice"], full["solution"]
    text = _render_advice(advice)
    if award:
        text = _render_award({**award, "seconds": full["solve_seconds"]}, solver.award_grid) + "\n" + text
    _show(args, {**advice, "award": award}, text)
    if full["timed_out"]:
        return EXIT_TIMEOUT
    return EXIT_OK if award else EXIT_NO_ANSWER


def cmd_why(args: argparse.Namespace) -> int:
    answer = _load(args).why(args.supplier, args.part, share_pct=args.share, qty=args.qty)
    _show(args, answer, _render_why(answer, args.supplier, args.part))
    return EXIT_NO_ANSWER if answer["status"] == "infeasible" else EXIT_OK


def cmd_targets(args: argparse.Namespace) -> int:
    report = _load(args).targets(args.supplier, args.part, limit=args.limit)
    return _show_priced(args, report, _render_targets)


def cmd_sensitivity(args: argparse.Namespace) -> int:
    return _show_priced(args, _load(args).sensitivity(args.step), _render_sensitivity)


def _show_priced(args: argparse.Namespace, report: dict, render: Any) -> int:
    if report["status"] == "ok":
        _show(args, report, render(report))
        return EXIT_OK
    if report["status"] == "unknown":
        raise SolveTimeout("no award was found in the time allowed")
    _show(args, report, _NO_AWARD)
    return EXIT_NO_ANSWER


def cmd_diagnose(args: argparse.Namespace) -> int:
    report = _load(args).diagnose()
    _show(args, report, _render_diagnosis(report))
    return EXIT_OK if report["status"] == "feasible" else EXIT_NO_ANSWER


def cmd_exceptions(args: argparse.Namespace) -> int:
    report = _load(args).exceptions(args.rule, counts=args.count, per=args.per)
    if report["status"] == "unknown" and not report["options"]:
        raise SolveTimeout("no award was found in the time allowed")
    _show(args, report, _render_exceptions(report))
    return EXIT_OK if report["options"] else EXIT_NO_ANSWER


def cmd_validate(args: argparse.Namespace) -> int:
    report = _load(args).validate()
    _show(args, report, _render_validation(report))
    return EXIT_NO_ANSWER if report["status"] == "error" else EXIT_OK


def cmd_rules(args: argparse.Namespace) -> int:
    rules = _load(args).rules()
    _show(args, rules, _render_rules(rules, args.file))
    return EXIT_OK


def cmd_whatif(args: argparse.Namespace) -> int:
    report = _load(args).compare_scenarios(_scenarios(args))
    _show(args, report, _render_scenarios(report))
    return EXIT_OK


def _scenarios(args: argparse.Namespace) -> list[dict]:
    """What-ifs from a file, or typed as "changes" or "name: changes"."""
    if args.scenarios_file:
        try:
            raw = json.loads(Path(args.scenarios_file).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise DataError(f"could not read {args.scenarios_file}: {exc}") from None
        return raw
    typed = [*(getattr(args, "changes", None) or []), *(args.scenario or [])]
    if not typed:
        raise DataError('say what to change, such as "supplier=TI unit_cost=+10%"')
    out: list[dict] = [{"name": "as it is", "changes": []}]
    for text in typed:
        name, colon, changes = text.partition(":")
        # A name comes before the first colon; a bare change has "=" there.
        if not colon or "=" in name or name.lstrip()[:1] in ("[", "{"):
            name, changes = text, text
        out.append({"name": name.strip(), "changes": changes.strip()})
    return out


def cmd_plan(args: argparse.Namespace) -> int:
    plan = _load(args).solve_multiperiod()
    if plan is None:
        _show(args, {"status": "infeasible", "tco": None, "plan": []},
              "\nNo plan covers demand. Compare each period's demand with the capacity up to then.")
        return EXIT_NO_ANSWER
    _show(args, plan, _render_plan(plan))
    return EXIT_OK


def cmd_trace(args: argparse.Namespace) -> int:
    trace = _load(args).solve_trace()
    _show(args, trace, _render_trace(trace))
    return EXIT_OK if trace["tco"] is not None else EXIT_NO_ANSWER


def cmd_report(args: argparse.Namespace) -> int:
    from . import report

    if args.file == "-":
        raise DataError("report needs a file, so that it can name its source")
    wanted = _scenarios(args) if (args.scenario or args.scenarios_file) else None
    payload = report.build(
        _load(args), args.file, scenarios=wanted, include_trace=not args.no_trace,
        sensitivity_step=args.step, command=_command_line(args.file, args.output, args.scenarios_file),
    )
    document = json.dumps(payload, indent=2, ensure_ascii=False) if args.json else report.render_html(payload)
    if args.output in (None, "-"):
        _out(document)
    else:
        try:
            write_whole(args.output, document)
        except OSError as exc:
            raise DataError(f"could not write {args.output}: {exc}") from None
        _out(f"wrote {args.output}")
    return EXIT_OK if payload["tco"] is not None else EXIT_NO_ANSWER


def _command_line(*paths: Optional[str]) -> str:
    """What was typed, with each path cut to its name: folders can name people and projects."""
    words = sys.argv[1:]
    for path in filter(None, paths):
        words = [w[: -len(path)] + os.path.basename(path) if w.endswith(path) else w for w in words]
    return " ".join(["p2clpfd", *map(shlex.quote, words)])


def cmd_verify(args: argparse.Namespace) -> int:
    from .audit import verify

    result = verify(args.report, args.file, solve=not args.no_solve, time_limit=args.time_limit)
    _show(args, result, _render_verify(result))
    return EXIT_OK if result["status"] == "ok" else EXIT_NO_ANSWER


def cmd_sample(args: argparse.Namespace) -> int:
    target = Path(args.output)
    if target.exists():
        raise DataError(f"{target} already exists")
    target.write_text((Path(__file__).parent / "sample.csv").read_text(encoding="utf-8"), encoding="utf-8")
    _out(f"wrote {target}\nNow try: p2clpfd {target}")
    return EXIT_OK


def cmd_doctor(args: argparse.Namespace) -> int:
    from .engine import find_swipl, swipl_version

    swipl = find_swipl()
    version = ".".join(map(str, swipl_version(swipl))) or "unknown"
    with Solver([{"part": "p", "supplier": "s", "demand": 2, "unit_cost": "1.5"}]) as solver:
        award = solver.solve()
    works = award is not None and award["tco"] == 3
    _show(args, {"p2clpfd": __version__, "python": sys.version.split()[0], "swipl": swipl,
                 "swipl_version": version, "engine_works": works},
          f"p2clpfd     {__version__}\npython      {sys.version.split()[0]}\nSWI-Prolog  {version} ({swipl})\n"
          f"engine      {'working' if works else 'NOT WORKING'}")
    return EXIT_OK if works else EXIT_BAD_INPUT


def cmd_mcp(_args: argparse.Namespace) -> int:
    from .mcp import serve

    serve()
    return EXIT_OK


# ── arguments ─────────────────────────────────────────────────────────────


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="p2clpfd",
        description="Find the cheapest award that follows your sourcing rules, and prove it.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "start here:\n"
            "  p2clpfd sample                 write an example file\n"
            "  p2clpfd quotes.csv             the award and what to do about it\n"
            "  p2clpfd doctor                 check the installation\n"
        ),
    )
    parser.add_argument("--version", action="version", version=f"p2clpfd {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="command")

    def command(name: str, func: Any, text: str, *aliases: str, solves: bool = True) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=text, description=text, aliases=aliases)
        p.add_argument("file", help=".csv, .tsv, .xlsx or .json with one row per quote, or - for stdin")
        p.add_argument("--sheet", help="worksheet to read from an Excel file (default: the first)")
        p.add_argument("--fix", action="append", metavar="CHANGES",
                       help='correct the data or add a rule first, such as "supplier=\'TI Inc\' rename=TI" or '
                            '"global_share_cap=40" (repeatable)')
        p.add_argument("--json", action="store_true", help="print JSON")
        if solves:
            p.add_argument("--increment", type=float, metavar="PCT",
                           help="award in steps of PCT%% of demand, such as 5 (default: any quantity)")
            p.add_argument("--time-limit", type=float, default=DEFAULT_TIME_LIMIT, metavar="SEC",
                           help="seconds before answering with the best so far (default: %(default)g)")
        p.set_defaults(func=func)
        return p

    def with_step(p: argparse.ArgumentParser) -> None:
        p.add_argument("--step", type=int, metavar="UNITS",
                       help="loosen quantities by UNITS and percentages by 1 point when pricing a rule "
                            "(default: a tenth, and 5 points)")

    def with_scenarios(p: argparse.ArgumentParser) -> None:
        p.add_argument("-s", "--scenario", action="append", metavar="[NAME:]CHANGES", help="a what-if (repeatable)")
        p.add_argument("--scenarios-file", metavar="FILE", help="JSON list of {name, changes}")

    with_step(command("advise", cmd_advise, "the award, and what to do about it"))
    p = command("solve", cmd_solve, "the cheapest award that follows the rules")
    p.add_argument("--max-cost", type=float, metavar="MONEY", help="refuse any award above this")
    p.add_argument("-o", "--output", metavar="FILE", help="also save the award as CSV")

    p = command("why", cmd_why, "why a supplier won or lost a part, and what more would cost")
    p.add_argument("supplier")
    p.add_argument("part")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--share", type=float, metavar="PCT", help="price giving them at least this %% of the part")
    group.add_argument("--qty", type=int, metavar="UNITS", help="price giving them at least this many")

    p = command("targets", cmd_targets, "the price at which each losing quote would start to win")
    p.add_argument("--supplier", help="only this supplier")
    p.add_argument("--part", help="only this part")
    p.add_argument("--limit", type=int, default=25, help="most rows to show (default: %(default)s)")

    with_step(command("sensitivity", cmd_sensitivity, "what each rule is costing", "levers"))

    p = command("whatif", cmd_whatif, "compare what-ifs with the event as it is", "scenarios")
    p.add_argument("changes", nargs="*", metavar="CHANGES", help='such as "supplier=TI unit_cost=+10%%"')
    with_scenarios(p)

    command("diagnose", cmd_diagnose, "when no award is possible, the smallest changes that allow one")
    p = command("exceptions", cmd_exceptions, "the cheapest places to break a rule that cannot hold everywhere")
    p.add_argument("--rule", action="append", choices=list(LIFTABLE), metavar="RULE",
                   help=f"a rule that may be broken: {', '.join(LIFTABLE)} (repeatable; default: "
                        f"all but {' and '.join(r for r in LIFTABLE if r not in BUYERS_RULES)})")
    p.add_argument("--count", action="append", type=int, metavar="N",
                   help="price this many exceptions (repeatable; default: the fewest possible, and up to 8 more)")
    p.add_argument("--per", choices=["award", "part"], default="award",
                   help="count each supplier on each part (award, the default), or parts with at least one exception")
    command("validate", cmd_validate, "check the data before deciding on it", solves=False)
    command("rules", cmd_rules, "read the rules back as the solver understands them")
    command("plan", cmd_plan, "buy across periods, carrying stock where it pays", "multiperiod")
    command("trace", cmd_trace, "how each rule narrowed what a supplier could win")

    p = command("report", cmd_report, "the whole decision as one HTML document")
    p.add_argument("-o", "--output", metavar="FILE", help="write here instead of stdout")
    p.add_argument("--no-trace", action="store_true", help="leave out how the rules narrowed the options")
    with_step(p)
    with_scenarios(p)

    p = sub.add_parser("verify", help="check a saved report against its quote file",
                       description="Check a saved report against its quote file: same file, every rule kept, the total "
                                   "adds up, and nothing cheaper exists.")
    p.add_argument("report", help="an award made with p2clpfd report, .html or .json")
    p.add_argument("file", help="the quote file it was made from")
    p.add_argument("--no-solve", action="store_true", help="do not solve again; SWI-Prolog is then not needed")
    p.add_argument("--time-limit", type=float, default=DEFAULT_TIME_LIMIT, metavar="SEC",
                   help="seconds to spend solving again (default: %(default)g)")
    p.add_argument("--json", action="store_true", help="print JSON")
    p.set_defaults(func=cmd_verify)
    p = sub.add_parser("sample", help="write an example file to start from")
    p.add_argument("output", nargs="?", default="quotes.csv")
    p.set_defaults(func=cmd_sample)
    p = sub.add_parser("doctor", help="check that everything is installed and works")
    p.add_argument("--json", action="store_true", help="print JSON")
    p.set_defaults(func=cmd_doctor)
    sub.add_parser("mcp", help="serve agents over MCP on stdio").set_defaults(func=cmd_mcp)
    parser.commands = set(sub.choices)  # type: ignore[attr-defined]
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    if argv and argv[0] not in parser.commands and (os.path.isfile(argv[0]) or argv[0] == "-"):
        argv.insert(0, "advise")
    if not argv:
        parser.print_help()
        return EXIT_OK
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        return 130
    except BrokenPipeError:
        # Whoever was reading, such as head, has seen enough.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return EXIT_OK
    except SolveTimeout as exc:
        sys.stderr.write(f"error: {printable(str(exc))}\n")
        return EXIT_TIMEOUT
    except (DataError, FileNotFoundError, SwiPrologNotFound) as exc:
        sys.stderr.write(f"error: {printable(str(exc))}\n")
        return EXIT_BAD_INPUT
    except EngineError as exc:
        sys.stderr.write(
            f"error: {printable(str(exc))}\n"
            "This is a bug in P2CLPFD, not in your data. Please report it with the kind of rules you used:\n"
            "https://github.com/ahmed-khalil-hafsi/P2CLPFD/issues\n"
            "Issues are public, and the message above can contain names and prices. Take those out first.\n"
        )
        return EXIT_BAD_INPUT


if __name__ == "__main__":
    raise SystemExit(main())
