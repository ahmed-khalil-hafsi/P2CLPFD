"""
The award as a document you can hand to someone else.

An award gets questioned later: by a stakeholder who
wanted their incumbent, by an auditor who was not in the room. That person
needs a document. This renders one file with the verdict, the award, the
negotiation agenda, any what-ifs and the reasoning, stamped with the source
file's checksum and the command that made it.

Nothing is loaded from anywhere: it opens from an email attachment on a
locked-down laptop, and it prints. It names every supplier's prices, so it is
for the buyer's side of the table only.

    build(solver, "quotes.csv")   -> the payload, a JSON-safe dict
    render_html(payload)          -> one HTML document
"""

from __future__ import annotations

import datetime
import csv
import html
import io
import json
import os
from typing import Any, Optional

from .audit import check, embed
from .errors import EngineError
from .safety import REPORT_MARK
from .text import SHARE_RULES, fix, left_out, limit, money, percent, price, share, span

# ── the reasoning ─────────────────────────────────────────────────────────

#: Each phase of the trace as (which of the buyer's rules it is, what it does).
_PHASE_LABELS: dict[str, tuple[str, str]] = {
    "demand": (
        "What has to be bought",
        "To begin with, any supplier who quoted could win anything from nothing to the whole part.",
    ),
    "gates": (
        "Qualification",
        "Suppliers who miss a delivery, lead time or certificate requirement are out before price is looked at.",
    ),
    "capacity": (
        "Capacity on each part",
        "Nobody can be awarded more than they said they can make, and whatever the others cannot "
        "cover, a supplier must.",
    ),
    "moq": (
        "Minimum orders",
        "A supplier gets nothing, or at least the smallest order they accept.",
    ),
    "shares": (
        "Share limits on each part",
        "The least and the most of a part each supplier may win.",
    ),
    "risk": (
        "How many suppliers each part needs",
        "Rules on the number of suppliers rule out splits that leave a part too thinly sourced.",
    ),
    "supplier_total": (
        "Each supplier's total capacity",
        "A supplier who can only make so much in total cannot be the answer to every part.",
    ),
    "global_share": (
        "Share of total volume",
        "Nobody may hold more of the whole than their ceiling allows, however cheap they are.",
    ),
    "routes": (
        "Route ceilings",
        "Suppliers who share a shipping corridor are limited together.",
    ),
    "final": (
        "The award",
        "Of everything still possible, this costs the least. Suppliers who ended at zero are not listed.",
    ),
}

#: Every rule the document can name, as (label, what it means, an example).
#:
#: The engine's names (`moq`, `max_global_share`) mean nothing to a reader, so
#: the document never prints them. The sentence and the example show on hover
#: and again in a glossary at the end, for whoever reads it on paper. Examples
#: come from `sample.csv`, so nobody mistakes them for their own award.
_RULES = {
    "capacity": (
        "capacity on this part",
        "The most this supplier can make of this one part.",
        "supplier2 can supply at most 150 of part1, so however cheap they "
        "are, unit 151 has to come from somebody else.",
    ),
    "global_capacity": (
        "total capacity",
        "The most this supplier can make across every part together, however "
        "the award is split between them.",
        "supplier2 can produce 400 units in total, so winning 300 of part1 "
        "leaves them only 100 for everything else.",
    ),
    "moq": (
        "minimum order",
        "The smallest order this supplier will accept. They take nothing at "
        "all, or at least this much. There is no middle.",
        "With a minimum order of 75 on part1, supplier2 can be awarded 0 or "
        "75 and up, but never 40.",
    ),
    "share_min": (
        "minimum share of this part",
        "The least of a part's demand this supplier must win. It guarantees "
        "them a place, usually to keep a second source warm.",
        "A 30% floor on part1's 250 units means supplier2 is awarded at least "
        "75 of them.",
    ),
    "share_max": (
        "maximum share of this part",
        "The most of a part's demand this supplier may win, however cheap "
        "they are.",
        "A 70% ceiling on part1's 250 units caps supplier2 at 175, and the "
        "remaining 75 go elsewhere even at a higher price.",
    ),
    "min_award": (
        "smallest award on this part",
        "Whoever is awarded any of this part gets at least this share of it, so a second source is a real one.",
        "At 20% on part1's 250 units, no supplier can be given fewer than 50 of them.",
    ),
    "min_suppliers": (
        "minimum suppliers per part",
        "How many different suppliers this part has to be split across. "
        "Dual-sourcing is this rule set to two.",
        "Requiring two suppliers on part1 splits it even when one supplier is "
        "cheapest on every single unit. That difference is the cost of the "
        "policy, not a worse answer.",
    ),
    "max_suppliers": (
        "maximum suppliers per part",
        "The most suppliers this part may be split across, which is how you "
        "keep the supply base from sprawling.",
        "A cap of 2 on part2 leaves the third-cheapest supplier out of the "
        "award however close their price was.",
    ),
    "max_global_share": (
        "cap on share of total volume",
        "The most of your whole awarded volume any one supplier may hold, "
        "the rule that stops a cheap supplier quietly becoming critical.",
        "A 40% cap over 470 total units stops supplier2 being awarded more "
        "than 188 of them, whatever they quote.",
    ),
    "route_capacity": (
        "route ceiling",
        "A limit on the combined volume of every supplier shipping through "
        "the same corridor. It binds a set of suppliers at once, which no "
        "per-supplier cap can express.",
        "Three suppliers all routing through one strait, with a ceiling of "
        "600 units, must have awards adding up to 600 or less between them.",
    ),
    "max_route_share": (
        "cap on a route's share",
        "The most of your total volume allowed to travel one route, so a "
        "single chokepoint cannot carry the whole portfolio.",
        "A 25% route cap keeps at most a quarter of your volume behind any "
        "one border crossing.",
    ),
    "spend_share_cap": (
        "cap on share of spend",
        "The most of the award's own spend any one supplier may have. One-off charges count, rebates do not.",
        "If the award comes to 20,000, a 40% cap stops supplier2 at 8,000. If a dearer award is needed, the 8,000 moves with it.",
    ),
    "spend_cap": (
        "spend limit",
        "The most this supplier may be paid in all, before rebates.",
        "With a limit of 10,000, supplier2 can win parts worth 10,000 together and no more.",
    ),
    "min_total_award": (
        "smallest total award",
        "The supplier takes nothing at all, or at least this much business across every part.",
        "At 5,000, supplier2 cannot be used for one small part worth 900.",
    ),
    "group_share_min": (
        "minimum share for a group",
        "The least of the award's spend that must go to a group of suppliers, such as local or diverse ones.",
        "At 30%, an award of 20,000 places at least 6,000 with local suppliers between them.",
    ),
    "group_share_max": (
        "maximum share for a group",
        "The most of the award's spend that may go to a group of suppliers taken together.",
        "At 25%, an award of 20,000 places at most 5,000 with suppliers new to you.",
    ),
    "max_total_suppliers": (
        "maximum suppliers in all",
        "The most suppliers that may win anything in the whole award.",
        "At 2, the third supplier wins nothing, even on the parts where they are cheapest.",
    ),
}


def _rule(name: Any) -> str:
    """Say a constraint the way a buyer would name it."""
    entry = _RULES.get(str(name))
    return entry[0] if entry else str(name).replace("_", " ")


def _rule_html(name: Any) -> str:
    """
    A rule name that explains itself when you point at it.

    `tabindex` earns the same tooltip from the keyboard, and the glossary at
    the end of the document repeats every definition; hover is the quick
    answer, not the only one, because this file gets printed.
    """
    entry = _RULES.get(str(name))
    if not entry:
        return _e(_rule(name))
    label, meaning, example = entry
    return (
        '<span class="rule" tabindex="0">' + _e(label)
        + '<span class="tip"><strong>' + _e(label[:1].upper() + label[1:])
        + "</strong>" + _e(meaning)
        + '<em>For example</em>' + _e(example) + "</span></span>"
    )


def _glossary(payload: dict) -> str:
    """
    Define every rule that actually shaped this award, and no others.

    A reader on paper has no tooltips, and a reader on a phone has no hover.
    Listing only the rules that appear keeps this from becoming a manual.
    """
    report = payload.get("sensitivity") or {}
    named = [
        row.get("constraint")
        for row in list(report.get("binding_constraints", []))
        + list(report.get("negotiation_levers", []))
    ]
    seen = [kind for kind in _RULES if kind in set(map(str, named))]
    if not seen:
        return ""

    rows = []
    for kind in seen:
        label, meaning, example = _RULES[kind]
        rows.append(
            "<dt>" + _e(label) + "</dt><dd>" + _e(meaning)
            + ' <span class="eg">For example: ' + _e(example) + "</span></dd>"
        )
    return (
        "<p>Only the rules that actually shaped this award are listed. A rule "
        "you wrote that does not appear here did not change the outcome.</p>"
        "<dl>" + "".join(rows) + "</dl>"
    )


_SEVERITY_LABELS = {
    "critical": "must fix",
    "warning": "check this",
    "opportunity": "worth doing",
    "info": "for the record",
}


# ── formatting ────────────────────────────────────────────────────────────


def _e(text: Any) -> str:
    """Escape for HTML. Supplier and part names come from a user's CSV."""
    return html.escape(str(text), quote=True)


# ── assembling the payload ────────────────────────────────────────────────


def summarize_trace(trace: dict) -> Optional[dict]:
    """
    Reduce a trace to the ranges each rule changed.

    Returns None when there is nothing to show.
    """
    previous: dict[tuple, tuple] = {}
    phases = []
    for phase in trace.get("phases", []):
        changed = []
        for var in phase["vars"]:
            who = (var["part"], var["supplier"])
            now = (var["min"], var["least"], var["max"], var["size"])
            before = previous.get(who)
            if before != now:
                changed.append({
                    "part": var["part"], "supplier": var["supplier"], "size": var["size"],
                    "now": span(*now[:3]), "was": span(*before[:3]) if before else "",
                })
            previous[who] = now
        name = phase["phase"]
        # A rule the buyer does not have, or that changed nothing, is noise.
        if changed or name == "final":
            label, explanation = _PHASE_LABELS.get(name, (name.replace("_", " "), ""))
            phases.append({"phase": name, "label": label, "explanation": explanation, "changed": changed})
    return {"phases": phases, "tco": trace.get("tco")} if phases else None


def _award_summary(solution: Optional[dict]) -> dict:
    """
    Roll the award up per supplier: the view the concentration finding is
    talking about, so a reader can check the claim rather than take it.

    `awarded` is what the line items add up to. It can differ from the TCO
    when a portfolio rebate applies, so the difference is reported rather
    than quietly absorbed.
    """
    if not solution:
        return {"suppliers": [], "awarded": 0, "adjustment": 0}

    totals: dict[str, dict] = {}
    for part in solution.get("allocations", []):
        for row in part.get("suppliers", []):
            qty = row.get("qty", 0)
            if qty <= 0:
                continue
            entry = totals.setdefault(
                row["supplier"], {"supplier": row["supplier"], "qty": 0, "spend": 0}
            )
            entry["qty"] += qty
            entry["spend"] += row.get("subtotal", 0) + row.get("fixed_cost", 0)

    awarded = sum(e["spend"] for e in totals.values())
    for entry in totals.values():
        entry["share_pct"] = share(entry["spend"], awarded)

    tco = solution.get("tco") or 0
    return {
        "suppliers": sorted(totals.values(), key=lambda e: -e["spend"]),
        "awarded": awarded,
        "adjustment": round(tco - awarded, 6),
    }


def award_csv(solution: dict) -> str:
    """The award as a table for a spreadsheet, one line per part and supplier."""
    from .safety import AWARD_HEADER

    out = io.StringIO()
    bundled = any("bundle" in row for entry in solution["allocations"] for row in entry["suppliers"])
    out.write(AWARD_HEADER + (",bundle" if bundled else "") + "\n")
    writer = csv.writer(out, lineterminator="\n")
    for entry in solution["allocations"]:
        for row in entry["suppliers"]:
            # A name that starts like a formula would run as one in Excel.
            names = ["'" + n if n[:1] in "=+-@" else n for n in (entry["part"], row["supplier"], row.get("bundle", ""))]
            line = [*names[:2], row["qty"], row["unit_cost"], row["subtotal"], row["fixed_cost"]]
            writer.writerow(line + names[2:] if bundled else line)
    return out.getvalue()


def build(
    solver,
    csv_path: str,
    *,
    scenarios: Optional[list[dict]] = None,
    include_trace: bool = True,
    sensitivity_step: Optional[int] = None,
    command: Optional[str] = None,
) -> dict:
    """
    Run everything the report shows and return it as one JSON-safe payload.

    Args:
        solver: a Solver with the event loaded.
        csv_path: the file it came from, for provenance.
        scenarios: what-ifs to compare, or None.
        include_trace: include the section on how each rule narrowed the options.
        sensitivity_step: how far to loosen each rule when pricing it.
        command: the command that made this, so a reader can repeat it.

    Returns:
        What :func:`render_html` takes, and what ``report --json`` prints.
    """
    assessment = solver.assess(sensitivity_step=sensitivity_step)
    solution = assessment["solution"]

    trace = None
    if include_trace and solution is not None:
        trace = summarize_trace(solver.solve_trace())

    if solution is not None:
        # The engine checked this award too. This is a second opinion, in another language.
        found = check(solver.event, solution, solver.award_grid)
        if found["problems"]:
            raise EngineError(f"the award failed the check before writing it down: {' '.join(found['problems'][:3])}")

    comparison = solver.compare_scenarios(scenarios) if scenarios else None

    from . import __version__

    return {
        "generated_at": datetime.datetime.now()
        .astimezone()
        .isoformat(timespec="seconds"),
        "version": __version__,
        "command": command,
        "engine": f"SWI-Prolog {solver.engine_version()}",
        "source": solver.source or {
            "path": os.path.abspath(csv_path), "name": os.path.basename(csv_path), "sheet": None, "sha256": None,
        },
        "corrections": solver.corrections,
        "verdict": assessment["advice"]["verdict"],
        "findings": assessment["advice"]["findings"],
        "tco": assessment["advice"]["tco"],
        "solve_seconds": round(assessment["solve_seconds"], 2),
        "allocation": solution,
        "summary": _award_summary(solution),
        "validation": assessment["validation"],
        "sensitivity": assessment["sensitivity"],
        "disqualified": assessment["disqualified"],
        "rebates": assessment["rebates"],
        "targets": assessment["targets"],
        "diagnosis": assessment["diagnosis"],
        "scenarios": comparison,
        "trace": trace,
        "award_grid": solver.award_grid,
    }


# ── rendering ─────────────────────────────────────────────────────────────

_CSS = """
:root {
  --ink: #1a1d21; --muted: #5c6670; --faint: #8a939c;
  --rule: #dfe3e8; --panel: #f7f8fa; --bg: #ffffff;
  --critical: #b42318; --warning: #b54708; --opportunity: #067647;
  --info: #5c6670; --bar: #c8cdd4; --bar-final: #067647;
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 40px 24px 80px; background: var(--bg); color: var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto,
               Helvetica, Arial, sans-serif;
  font-size: 15px; line-height: 1.55;
}
.sheet { max-width: 860px; margin: 0 auto; }
header { border-bottom: 2px solid var(--ink); padding-bottom: 20px; }
h1 { font-size: 22px; margin: 0 0 4px; letter-spacing: -0.01em; }
.subtitle { color: var(--muted); font-size: 14px; margin: 0; }
.headline {
  font-size: 34px; font-weight: 600; letter-spacing: -0.02em;
  margin: 24px 0 2px;
}
.headline .unit { font-size: 15px; font-weight: 400; color: var(--muted); }
section { margin-top: 40px; }
h2 {
  font-size: 12px; text-transform: uppercase; letter-spacing: 0.09em;
  color: var(--muted); margin: 0 0 14px; padding-bottom: 8px;
  border-bottom: 1px solid var(--rule); font-weight: 600;
}
h3 { font-size: 15px; margin: 24px 0 8px; font-weight: 600; }
p { margin: 0 0 12px; }
.verdict { font-size: 17px; line-height: 1.5; margin: 0; }
.scroll { overflow-x: auto; margin: 8px 0 4px; }
table { width: 100%; border-collapse: collapse; font-size: 14px; }
th {
  text-align: left; font-weight: 600; font-size: 11px; color: var(--muted);
  text-transform: uppercase; letter-spacing: 0.06em;
  border-bottom: 1px solid var(--rule); padding: 6px 10px 6px 0;
}
td { padding: 7px 10px 7px 0; border-bottom: 1px solid var(--rule); }
td.num, th.num {
  text-align: right; padding-right: 0; padding-left: 12px;
  font-variant-numeric: tabular-nums;
}
tr.total td { font-weight: 600; border-bottom: 2px solid var(--ink); }
tr.total td.label { color: var(--muted); font-weight: 400; }
.finding {
  display: flex; align-items: flex-start; gap: 12px; padding: 12px 0;
  border-bottom: 1px solid var(--rule);
}
.finding:last-child { border-bottom: none; }
.chip {
  flex: 0 0 auto; font-size: 10px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.06em; padding: 3px 7px; border-radius: 3px;
  border: 1px solid currentColor; white-space: nowrap; margin-top: 2px;
  align-self: flex-start;
}
.chip.critical { color: var(--critical); }
.chip.warning { color: var(--warning); }
.chip.opportunity { color: var(--opportunity); }
.chip.info { color: var(--info); }
.panel {
  background: var(--panel); border: 1px solid var(--rule); border-radius: 4px;
  padding: 14px 16px; font-size: 13px; color: var(--muted);
}
.phase { margin: 0 0 4px; padding: 16px 0 4px; border-top: 1px solid var(--rule); }
.phase:first-of-type { border-top: none; }
.phase-why { color: var(--muted); font-size: 13px; margin: 0 0 10px; }
.bar-track {
  background: var(--panel); border: 1px solid var(--rule); height: 9px;
  border-radius: 2px; overflow: hidden; min-width: 90px; margin-left: 24px;
}
.bar-fill { background: var(--bar); height: 100%; }
.bar-fill.final { background: var(--bar-final); }
.was { color: var(--faint); }
.rule {
  position: relative; border-bottom: 1px dotted var(--faint); cursor: help;
}
.rule .tip {
  position: absolute; left: 0; top: calc(100% + 6px); z-index: 20;
  display: none; width: 320px; max-width: calc(100vw - 48px);
  background: var(--ink); color: #f4f5f7; border-radius: 4px;
  padding: 11px 13px; font-size: 12.5px; line-height: 1.5; font-weight: 400;
  text-transform: none; letter-spacing: 0; box-shadow: 0 6px 20px rgba(0,0,0,.28);
}
.rule:hover .tip, .rule:focus .tip, .rule:focus-within .tip { display: block; }
.rule .tip strong, .rule .tip em {
  display: block; font-style: normal; margin-bottom: 3px;
}
.rule .tip strong { color: #fff; }
.rule .tip em {
  margin-top: 9px; color: var(--faint); font-size: 10px; font-weight: 700;
  text-transform: uppercase; letter-spacing: 0.07em;
}
dl { margin: 0; }
dt { font-weight: 600; margin-top: 16px; }
dt:first-child { margin-top: 0; }
dd { margin: 3px 0 0; color: var(--muted); }
.eg { display: block; margin-top: 3px; color: var(--faint); }
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 12.5px;
}
footer {
  margin-top: 56px; padding-top: 16px; border-top: 1px solid var(--rule);
  color: var(--faint); font-size: 12px;
}
/* A SHA-256 is 64 unbreakable characters: the one thing on the page that
   can push a phone-width layout sideways. */
footer .mono { overflow-wrap: anywhere; }
footer code {
  display: block; margin: 6px 0; padding: 8px 10px; background: var(--panel);
  border: 1px solid var(--rule); border-radius: 3px; color: var(--muted);
  overflow-wrap: anywhere;
}
.none { color: var(--faint); font-style: italic; }
@media print {
  body { padding: 0; font-size: 11pt; }
  section { break-inside: avoid; margin-top: 26px; }
  .phase, .finding, table, dd { break-inside: avoid; }
  /* Paper has no pointer. The glossary carries these definitions. */
  .rule { border-bottom: none; }
  .rule .tip { display: none !important; }
  a { text-decoration: none; color: inherit; }
}
"""


#: Written out rather than interpolated: an f-string cannot carry a
#: backslash-escaped quote on Python 3.9, which this package still supports.
_NUM = ' class="num"'


def _table(headers: list[tuple[str, bool]], rows: list[list[str]],
           total: Optional[list[str]] = None, scroll: bool = True) -> str:
    """
    Render a table. Each header is (label, is_numeric).

    Cells are inserted as-is, because callers pass HTML fragments (a bar, a
    struck-through range). Every caller is therefore responsible for running
    user-supplied text: supplier and part names: through :func:`_e` first.

    `scroll` wraps the table so a wide one scrolls inside itself instead of
    dragging the page sideways on a phone. Pass False when a cell carries a
    tooltip: the wrapper clips in both directions, which would cut the
    tooltip off.
    """
    if not rows:
        return '<p class="none">Nothing to show.</p>'

    head = "".join(
        "<th" + (_NUM if num else "") + ">" + _e(label) + "</th>"
        for label, num in headers
    )
    body = []
    for row in rows:
        cells = "".join(
            "<td" + (_NUM if headers[i][1] else "") + ">" + str(cell) + "</td>"
            for i, cell in enumerate(row)
        )
        body.append("<tr>" + cells + "</tr>")
    if total:
        cells = "".join(
            '<td class="' + ("num" if headers[i][1] else "label") + '">'
            + str(cell) + "</td>"
            for i, cell in enumerate(total)
        )
        body.append('<tr class="total">' + cells + "</tr>")
    table = (
        "<table><thead><tr>" + head + "</tr></thead><tbody>"
        + "".join(body) + "</tbody></table>"
    )
    return '<div class="scroll">' + table + "</div>" if scroll else table


def _render_findings(findings: list[dict]) -> str:
    if not findings:
        return '<p class="none">Nothing worth flagging.</p>'
    out = []
    for finding in findings:
        severity = finding.get("severity", "info")
        label = _SEVERITY_LABELS.get(severity, severity)
        out.append(
            f'<div class="finding"><span class="chip {_e(severity)}">{_e(label)}</span>'
            f'<span>{_e(finding.get("say_to_user", ""))}</span></div>'
        )
    return "".join(out)


def _render_award(payload: dict) -> str:
    solution = payload.get("allocation")
    if not solution:
        return (
            '<p class="none">No award: the rules as written cannot all hold at once.</p>'
        ) + _render_fixes(payload.get("diagnosis"))

    out = []
    for part in solution.get("allocations", []):
        rows = []
        awarded = [s for s in part.get("suppliers", []) if s.get("qty", 0) > 0]
        volume = sum(s["qty"] for s in awarded)
        spend = sum(s.get("subtotal", 0) + s.get("fixed_cost", 0) for s in awarded)
        for supplier in awarded:
            one_off = supplier.get("fixed_cost", 0)
            rows.append([
                _e(supplier["supplier"]) + (f" (bundle {_e(supplier['bundle'])})" if "bundle" in supplier else ""),
                f"{supplier['qty']:,}",
                f"{share(supplier['qty'], volume)}%",
                price(supplier.get("unit_cost", 0)),
                money(one_off) if one_off else "&mdash;",
                money(supplier.get("subtotal", 0) + one_off),
            ])
        out.append(f"<h3>{_e(part['part'])}</h3>")
        out.append(_table(
            [("supplier", False), ("quantity", True), ("share", True),
             ("unit", True), ("one-off", True), ("cost", True)],
            rows,
            ["total", f"{volume:,}", "100%", "", "", money(spend)],
        ))
    return "".join(out)


def _render_fixes(diagnosis: Optional[dict]) -> str:
    """Each change that would, on its own, make an award possible."""
    diagnosis = diagnosis or {}
    groups = diagnosis.get("parts") or ([diagnosis] if diagnosis.get("fixes") else [])
    out = []
    for group in groups:
        title = f"What would unblock {group['part']}" if "part" in group else "What would unblock it"
        out.append(f"<h3>{_e(title)}</h3>")
        if group["fixes"]:
            out.append('<p class="phase-why">Any one of these is enough.</p>')
            out.append(_table([("change", False)], [[_e(fix(f))] for f in group["fixes"]]))
        else:
            out.append("<p>No single change is enough: more than one rule has to give.</p>")
    return "".join(out)


def _render_targets(payload: dict) -> str:
    rows = [
        [_e(t["supplier"]), _e(t["part"]), price(t["quoted_price"]), price(t["winning_quote"]), percent(t["gap_pct"])]
        for t in (payload.get("targets") or {}).get("targets", [])[:15]
        if t["winning_quote"] > 0
    ]
    if not rows:
        return ""
    return (
        "<p>Each losing quote, and the price below which it would start to win volume, "
        "closest first. Every other quote and rule stays as it is.</p>"
        + _table([("supplier", False), ("part", False), ("quoted", True), ("wins below", True), ("gap", True)], rows)
    )


def _render_summary(payload: dict) -> str:
    summary = payload.get("summary") or {}
    suppliers = summary.get("suppliers", [])
    if not suppliers:
        return ""

    rows = [
        [
            _e(row["supplier"]),
            f"{row['qty']:,}",
            money(row["spend"]),
            f"{row['share_pct']}%",
        ]
        for row in suppliers
    ]
    table = _table(
        [("supplier", False), ("quantity", True), ("spend", True), ("% of spend", True)],
        rows,
        ["awarded", "", money(summary.get("awarded", 0)), "100%"],
    )

    adjustment = summary.get("adjustment", 0)
    note = ""
    if adjustment:
        direction = "reduce" if adjustment < 0 else "add to"
        note = (
            f'<p class="panel">Rebates earned across all '
            f"parts {direction} the line-item total by "
            f"{money(abs(adjustment))}, which is why the cost of ownership is "
            f"{money(payload.get('tco'))} rather than "
            f"{money(summary.get('awarded', 0))}.</p>"
        )
    return table + note


def _render_validation(payload: dict) -> str:
    report = payload.get("validation") or {}
    status = report.get("status", "unknown")
    headline = {
        "ok": "The data is fit to decide on.",
        "warning": "The data is usable, but something in it looks unintended.",
        "error": "Do not act on this result until the data is fixed.",
    }.get(status, status)
    issues = report.get("issues", [])
    if not issues:
        return f"<p>{_e(headline)}</p>"
    rows = [
        [_e(_SEVERITY_LABELS.get(i.get("severity"), i.get("severity", ""))),
         _e(i.get("message", ""))]
        for i in issues
    ]
    return f"<p>{_e(headline)}</p>" + _table(
        [("severity", False), ("what was found", False)], rows
    )


def _used_against_limit(payload: dict, binding: dict) -> tuple[str, str]:
    """
    One rule's usage and limit on the same scale.

    The engine counts usage in units even where the limit is a percentage, and
    a row reading "used 188, limit 40" is a defect in a document.
    """
    used, most = binding.get("used"), binding.get("limit")
    kind = str(binding.get("constraint"))
    if kind not in SHARE_RULES or not isinstance(used, (int, float)):
        return _e(limit(kind, used)), _e(limit(kind, most))
    whole = _whole_for(payload, kind, binding.get("part"))
    if not whole:
        return _e(used), _e(most)
    return f"{share(used, whole)}%", _e(limit(kind, most))


def _whole_for(payload: dict, kind: str, part: Optional[str]) -> int:
    """The volume a share rule is a share *of*: one part, or the portfolio."""
    allocation = payload.get("allocation") or {}
    if kind in ("max_global_share", "max_route_share"):
        return sum(
            row.get("qty", 0)
            for entry in allocation.get("allocations", [])
            for row in entry.get("suppliers", [])
        )
    for entry in allocation.get("allocations", []):
        if entry.get("part") == part:
            return sum(row.get("qty", 0) for row in entry.get("suppliers", []))
    return 0


def _render_sensitivity(payload: dict) -> str:
    report = payload.get("sensitivity") or {}
    if report.get("status") != "ok":
        return '<p class="none">No award, so there is nothing to negotiate over.</p>'

    out = []
    levers = [l for l in report.get("negotiation_levers", []) if l.get("savings", 0) > 0]
    if levers:
        rows = [
            [
                _rule_html(lever["constraint"]),
                _e(lever.get("supplier") or lever.get("route") or lever.get("group") or ""),
                _e(lever.get("part") or ""),
                _e(limit(lever["constraint"], lever.get("relaxed_limit"))),
                money(lever.get("savings", 0)),
                f"{share(lever.get('savings', 0), payload.get('tco') or 0)}%",
            ]
            for lever in levers
        ]
        out.append(
            "<p>Each row is a rule that is costing money, and what it would "
            "save to move it one step. This is the call sheet.</p>"
        )
        out.append(_table(
            [("rule", False), ("applies to", False), ("part", False),
             ("relax to", True), ("saves", True), ("of total", True)],
            rows, scroll=False,
        ))
    else:
        out.append(
            "<p>No rule is costing you money. Savings here would have to come "
            "from better prices, not looser rules.</p>"
        )

    binding = report.get("binding_constraints", [])
    if binding:
        rows = []
        for b in binding:
            used, most = _used_against_limit(payload, b)
            rows.append([
                _rule_html(b["constraint"]),
                _e(b.get("supplier") or b.get("route") or b.get("group") or ""),
                _e(b.get("part") or ""),
                used,
                most,
            ])
        out.append("<h3>What the award is pressed against</h3>")
        out.append(
            '<p class="phase-why">These rules are active: the award sits '
            "exactly on their limit. A rule not listed here is not shaping "
            "the outcome.</p>"
        )
        out.append(_table(
            [("rule", False), ("applies to", False), ("part", False),
             ("used", True), ("limit", True)],
            rows, scroll=False,
        ))
    return "".join(out)


def _render_scenarios(payload: dict) -> str:
    report = payload.get("scenarios")
    if not report:
        return ""
    deltas = {d["name"]: d for d in report.get("deltas", [])}
    rows = []
    for result in report.get("results", []):
        delta = deltas.get(result["name"])
        rows.append([
            _e(result["name"]),
            _e(result.get("status", "")),
            money(result["tco"]) if result.get("tco") not in (None, "-") else "&mdash;",
            _signed(delta["delta"]) if delta else "&mdash;",
            f"{delta['pct']:+}%" if delta else "&mdash;",
        ])
    return (
        "<p>The same data under different rules, each solved in full, so a "
        "difference is the real price of that choice.</p>"
        + _table(
            [("scenario", False), ("status", False), ("cost", True),
             ("difference", True), ("", True)],
            rows,
        )
    )


def _render_excluded(payload: dict) -> str:
    excluded = payload.get("disqualified") or []
    if not excluded:
        return ""
    rows = [
        [_e(row.get("supplier", "")), _e(row.get("part", "")),
         _e("; ".join(row.get("reasons", [])))]
        for row in excluded
    ]
    return (
        "<p>These suppliers were removed by qualification rules before price "
        "was considered at all. No price could have bought them back in, so "
        'if one of them should have been in the award, the rule is what to '
        "change.</p>"
        + _table([("supplier", False), ("part", False), ("why", False)], rows)
    )


#: Rows shown per rule in the reasoning. Past this nobody is reading.
_TRACE_ROWS = 40


def _render_trace(payload: dict) -> str:
    trace = payload.get("trace")
    if not trace:
        return ""
    widest = max((v["size"] for p in trace["phases"] for v in p["changed"]), default=1)
    out = [
        "<p>Each step is one kind of rule taking options away. The range is what a supplier "
        "could still be awarded after it. When someone asks why a supplier could not have "
        "more, the answer is the step where their range closed.</p>"
    ]
    for phase in trace["phases"]:
        final = phase["phase"] == "final"
        out.append(f'<div class="phase"><h3>{_e(phase["label"])}</h3>')
        if phase["explanation"]:
            out.append(f'<p class="phase-why">{_e(phase["explanation"])}</p>')
        rows = []
        for var in phase["changed"][:_TRACE_ROWS]:
            width = max(2, round(var["size"] * 100 / widest))
            rows.append([
                _e(f"{var['supplier']} on {var['part']}"),
                f'<span class="was">{_e(var["was"])}</span>',
                _e(var["now"]),
                f'<div class="bar-track"><div class="bar-fill{" final" if final else ""}" '
                f'style="width:{width}%"></div></div>',
            ])
        out.append(_table(
            [("supplier on part", False), ("could have been", True), ("now", True), ("", False)], rows,
        ))
        hidden = len(phase["changed"]) - _TRACE_ROWS
        if hidden > 0:
            out.append(f'<p class="none">and {hidden:,} more</p>')
        out.append("</div>")
    return "".join(out)


def _signed(value: float) -> str:
    return ("+" if value >= 0 else "-") + money(abs(value))


def _subtitle(payload: dict) -> str:
    """The claim the document makes about its award, and no larger one."""
    award = payload.get("allocation")
    if not award:
        return "No award satisfies every rule in the data below."
    grid = payload.get("award_grid") or {}
    steps = set((grid.get("per_part") or {}).values())
    if grid.get("requested"):
        steps.add(grid["requested"])
    scope = "satisfies every rule in the data below"
    if steps:
        scope += f" and splits volume in steps of {'/'.join(percent(s) for s in sorted(steps))}"
    if award.get("optimal", True):
        return f"Proven to be the cheapest award that {scope}.{_e(left_out(award))}"
    gap = money(award["tco"] - award["lower_bound"])
    return (
        f"An award that {scope}. It is at most {gap} ({percent(award['gap_pct'])}) "
        f"above the cheapest one possible.{_e(left_out(award))}"
    )


def _repeatable(payload: dict) -> str:
    """What someone who runs it again should expect, and no more."""
    award = payload.get("allocation")
    if award and not award.get("optimal", True):
        return ("The solve stopped at its time limit, so a faster or slower computer can find a different award "
                "that keeps the same rules.")
    return "The same file and settings give the same cost."


def _render_corrections(payload: dict) -> str:
    changes = payload.get("corrections")
    if not changes:
        return ""
    return "<p>Changed after reading the file:</p>" + "".join(
        f"<code>{_e(c if isinstance(c, str) else json.dumps(c, ensure_ascii=False))}</code>" for c in changes)


def render_html(payload: dict) -> str:
    """
    Render the payload as one self-contained HTML document.

    Takes no solver and reads no files, so it is safe to call on a stored
    payload: and testable without SWI-Prolog.
    """
    source = payload.get("source", {})
    tco = payload.get("tco")
    title = f"Sourcing award: {_e(source.get('name', 'quotes'))}"

    sections = [
        ("The verdict", f'<p class="verdict">{_e(payload.get("verdict", ""))}</p>'),
        ("What to look at", _render_findings(payload.get("findings", []))),
        ("The award", _render_award(payload)),
        ("Who ends up with what", _render_summary(payload)),
        ("Where to negotiate", _render_sensitivity(payload)),
        ("Quotes that nearly won", _render_targets(payload)),
        ("What if", _render_scenarios(payload)),
        ("Suppliers not in the award", _render_excluded(payload)),
        ("Was the data fit to decide on", _render_validation(payload)),
        ("How the rules narrowed it down", _render_trace(payload)),
        ("What these rules mean", _glossary(payload)),
    ]

    body = "".join(
        f"<section><h2>{_e(heading)}</h2>{content}</section>"
        for heading, content in sections
        if content
    )

    headline = (
        f'<div class="headline">{money(tco)} '
        '<span class="unit">total cost of ownership</span></div>'
        if tco is not None
        else '<div class="headline">No feasible award</div>'
    )

    generated = payload.get("generated_at", "")
    checksum = source.get("sha256") or "unavailable"
    command = payload.get("command")
    reproduce = (
        f"<p>Produced by:</p><code>{_e(command)}</code>" if command else ""
    )

    engine = f" on {payload['engine']}" if payload.get("engine") else ""
    # The name is enough to find the file. Its folder can name people and projects.
    origin = source.get("name", "")
    if source.get("sheet"):
        origin += f" [{source['sheet']}]"
    subtitle = _subtitle(payload)
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
{REPORT_MARK}
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>{title}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="sheet">
<header>
  <h1>{title}</h1>
  <p class="subtitle">{subtitle}</p>
  {headline}
</header>
{body}
<footer>
  <p>Generated {_e(generated)} by P2CLPFD {_e(payload.get("version", ""))}{_e(engine)} from
     <span class="mono">{_e(origin)}</span>, which had
     SHA-256 <span class="mono">{_e(checksum)}</span>. The solve took
     {_e(payload.get("solve_seconds", 0))}s.</p>
  {reproduce}
  {_render_corrections(payload)}
  <p>To check this award against that file, run <span class="mono">p2clpfd verify</span> with this
     document and the file. {_repeatable(payload)}</p>
  <p>This document holds every supplier's prices. Do not send it to a supplier.</p>
</footer>
{embed(payload)}
</div>
</body>
</html>
"""
