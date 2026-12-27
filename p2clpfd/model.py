"""
What the columns mean.

An :class:`Event` is a sourcing event as facts: ``{("cost", "TI", "ABC"): 89}``.
It is built from a table, changed by what-ifs, and handed to the engine as
rows. Money and percentages are exact fractions throughout, so 4.20 is 4.20.

Anything that cannot be read raises :class:`DataError` naming the cell. A rule
that is silently dropped gives a confident answer to the wrong question.
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from fractions import Fraction
from typing import Any, NamedTuple, Optional

from .errors import DataError
from .safety import clean_name
from .sheet import Table

PPM = 10_000  # one percent, in parts per million


class Column(NamedTuple):
    """One column a file may have."""

    scope: str  # pair | part | supplier | region | route | event | period
    kind: str   # name | names | units | count | days | money | signed_money | pct | flag
    help: str
    aliases: tuple[str, ...] = ()


COLUMNS: dict[str, Column] = {
    "part": Column("key", "name", "Part, item or lot being bought.",
                   ("item", "sku", "part_number", "part_no", "item_number", "item_no", "material", "material_number",
                    "lot", "component")),
    "supplier": Column("key", "name", "Supplier making the quote.",
                       ("vendor", "bidder", "manufacturer", "supplier_name", "vendor_name")),
    "demand": Column("part", "units", "Units of this part to buy. Repeat it on each of the part's rows, or fill it once.",
                     ("quantity", "qty", "volume", "annual_volume", "annual_demand", "eau")),
    "unit_cost": Column("pair", "money", "Quoted unit price. Decimals are fine.",
                        ("price", "unit_price", "cost", "quote", "bid", "quoted_price", "price_per_unit")),
    "tier_from": Column("pair", "units", "This row's price applies from this many units. Use one row per price break.",
                        ("price_break", "break_qty", "from_qty", "tier_qty")),
    "price_breaks": Column("pair", "breaks", "All price breaks in one cell: 1:4.20; 1000:3.90; 5000:3.60.",
                           ("tiers", "price_tiers", "volume_breaks")),
    "capacity": Column("pair", "units", "Most this supplier can deliver of this part.",
                       ("max_qty", "max_quantity", "max_capacity", "annual_capacity")),
    "moq": Column("pair", "units", "Minimum order. The supplier gets nothing or at least this much.",
                  ("min_order", "minimum_order", "min_order_qty", "min_order_quantity",
                   "minimum_order_qty", "minimum_order_quantity")),
    "share_min": Column("pair", "pct", "Least % of the part this supplier must win. Above 0 it guarantees them a place.",
                        ("min_share",)),
    "share_max": Column("pair", "pct", "Most % of the part this supplier may win.", ("max_share",)),
    "fixed_cost": Column("pair", "money", "One-off charge if the supplier is awarded the part, such as tooling.",
                         ("tooling", "tooling_cost", "nre", "setup_cost", "one_off_cost")),
    "lead_time": Column("pair", "days", "Quoted lead time in days.", ("lead_time_days",)),
    "min_suppliers": Column("part", "count", "Split the part across at least this many suppliers."),
    "max_suppliers": Column("part", "count", "Split the part across at most this many suppliers."),
    "dual_source": Column("part", "flag", "yes means at least two suppliers.", ("dual_sourcing",)),
    "max_lead_time": Column("part", "days", "Suppliers slower than this are out."),
    "share_increment": Column("part", "pct", "Award in steps of this % of demand. Must divide 100.", ("award_step",)),
    "required_certs": Column("part", "names", "Certificates a supplier must hold, separated by semicolons.",
                             ("required_certifications",)),
    "holding_cost": Column("part", "money", "Cost of carrying one unit into the next period."),
    "noncost_adj": Column("supplier", "signed_money", "Added to every unit's cost for quality or risk. May be negative.",
                          ("noncost_adjustment",)),
    "global_capacity": Column("supplier", "units", "Most this supplier can deliver across all parts.",
                              ("total_capacity",)),
    "global_share_cap": Column("supplier", "pct", "Most % of all volume this supplier may win.",
                               ("max_global_share",)),
    "otif": Column("supplier", "pct", "Supplier's on-time-in-full record, %."),
    "certifications": Column("supplier", "names", "Certificates the supplier holds, separated by semicolons.",
                             ("certs",)),
    "rebate_threshold": Column("supplier", "units", "Total units that earn the rebate."),
    "rebate_pct": Column("supplier", "pct", "% off the supplier's whole spend once the threshold is reached."),
    "region": Column("supplier", "name", "Region the supplier ships from."),
    "fx_rate": Column("region", "pct", "Price multiplier for the region, %. 105 adds 5%."),
    "logistics_cost": Column("region", "money", "Freight and duty per unit from the region.", ("freight",)),
    "route": Column("supplier", "name", "Shipping corridor the supplier depends on."),
    "route_capacity": Column("route", "units", "Most units the corridor can carry."),
    "route_share_cap": Column("route", "pct", "Most % of all volume allowed through the corridor."),
    "min_otif": Column("event", "pct", "Suppliers below this on-time record are out, everywhere."),
    "period": Column("period", "count", "Period number. Demand and capacity on the row then apply to that period."),
}

_ALIASES = {alias: name for name, col in COLUMNS.items() for alias in col.aliases}

#: Column -> fact it is stored as, where the two differ.
_FACT = {
    "unit_cost": "cost", "global_share_cap": "max_global_share", "route_share_cap": "max_route_share",
    "noncost_adj": "noncost_adjustment", "route": "supplier_route",
}

#: Facts whose key starts with the part and then the supplier.
_PART_FIRST = {"share_min", "share_max"}

#: Where the supplier and the part sit in each fact's key; 0 is its name.
_SUPPLIER_AT = {n: 1 for n in (
    "cost", "tier", "capacity", "moq", "fixed_cost", "lead_time", "global_capacity", "max_global_share",
    "noncost_adjustment", "region", "rebate", "supplier_route", "otif", "certification", "period_capacity",
)} | {"share_min": 2, "share_max": 2}
_PART_AT = {n: 2 for n in ("cost", "tier", "capacity", "moq", "fixed_cost", "lead_time", "period_capacity")} | {
    n: 1 for n in ("demand", "share_min", "share_max", "min_suppliers", "max_suppliers", "dual_source",
                   "share_increment", "max_lead_time", "required_cert", "period_demand", "holding_cost")}

_MONEY_FACTS = {"cost", "tier", "fixed_cost", "noncost_adjustment", "logistics_cost", "holding_cost"}
_PCT_FACTS = {"share_min", "share_max", "share_increment", "default_increment", "max_global_share", "fx_rate",
              "max_route_share", "otif", "min_otif"}


# ── cells ─────────────────────────────────────────────────────────────────

_CURRENCY = "$€£¥₹"
_SYMBOLS = {"€": "EUR", "£": "GBP", "₹": "INR"}  # $ and ¥ each name several currencies
_TRUE = {"1", "yes", "y", "true", "t", "x"}
_FALSE = {"0", "no", "n", "false", "f"}


def number(text: str, decimal_comma: bool = False) -> Fraction:
    """
    Read a number the way a spreadsheet user types it.

    Accepts 1,000,000 and $4.20. Raises ValueError with the reason when a
    value could honestly be read two ways.
    """
    raw = text.strip().replace("\u00a0", "").replace(" ", "").replace("\u2212", "-")
    sign = -1 if raw.startswith("-") else 1
    body = raw.lstrip("+-").strip(_CURRENCY)
    if decimal_comma:
        if "," in body:
            body = body.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"\d{1,3}(\.\d{3})+", body):
            raise ValueError("could mean thousands or decimals. Write it without separators")
    elif "," in body:
        if not re.fullmatch(r"\d{1,3}(,\d{3})+(\.\d+)?", body):
            raise ValueError("has a comma in an unexpected place. Write 1234.56")
        body = body.replace(",", "")
    if not re.fullmatch(r"(\d+(\.\d*)?|\.\d+)([eE][+-]?\d{1,2})?", body):
        raise ValueError("is not a number")
    return sign * Fraction(body)


def parse(column: str, text: str, decimal_comma: bool = False) -> Any:
    """One cell as a value. Raises ValueError with a reason a buyer can act on."""
    kind = COLUMNS[column].kind
    if kind == "name":
        return clean_name(text)
    if kind == "names":
        return tuple(dict.fromkeys(clean_name(n) for n in re.split(r"[;|]", text) if n.strip()))
    if kind == "flag":
        if text.lower() in _TRUE:
            return True
        if text.lower() in _FALSE:
            return False
        raise ValueError("should be yes or no")
    if kind == "breaks":
        return _parse_breaks(text, decimal_comma)
    if kind == "pct":
        value = number(text.strip().removesuffix("%"), decimal_comma)
        if value < 0:
            raise ValueError("cannot be negative")
        if (value * PPM).denominator != 1:
            value = Fraction(round(value * PPM), PPM)
        return value
    value = number(text, decimal_comma)
    if value < 0 and kind != "signed_money":
        raise ValueError("cannot be negative")
    if kind in ("units", "count", "days") and value.denominator != 1:
        raise ValueError(
            "is not a whole number. Quantities are whole units: use a smaller unit, such as kg instead of tonnes"
            if kind == "units" else "is not a whole number"
        )
    return value


def _parse_breaks(text: str, decimal_comma: bool) -> dict[int, Fraction]:
    breaks: dict[int, Fraction] = {}
    for piece in filter(None, (p.strip() for p in text.split(";"))):
        start, colon, price = piece.partition(":")
        if not colon:
            raise ValueError("should look like 1:4.20; 1000:3.90")
        quantity = number(start.strip().rstrip("+"), decimal_comma)
        if quantity.denominator != 1 or quantity < 0:
            raise ValueError("has a price break that is not a whole quantity")
        cost = number(price, decimal_comma)
        if cost < 0:
            raise ValueError("has a negative price")
        if int(quantity) in breaks:
            raise ValueError(f"lists {quantity} twice")
        breaks[int(quantity)] = cost
    return breaks


def canonical(heading: str) -> Optional[str]:
    """The column a heading means, or None."""
    for name in (heading, _UNIT.sub("", heading)):
        key = _key(name)
        if key in COLUMNS or key in _ALIASES:
            return _ALIASES.get(key, key)
    return None


#: "(EUR)" or "[days]" after a heading. Not "(per 100)", which changes the price.
_UNIT = re.compile(r"\s*[(\[]\s*([A-Z]{3}|[$€£¥₹%]|days?|units?|pcs|pieces|ea)\s*[)\]]\s*$")


def _key(heading: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", heading.lower()).strip("_")


def closest(word: str, options: Any) -> str:
    """', did you mean X?' or nothing."""
    by_lower = {str(o).lower(): str(o) for o in options}
    hit = difflib.get_close_matches(str(word).lower(), list(by_lower), n=1, cutoff=0.7)
    return f" Did you mean {by_lower[hit[0]]}?" if hit else ""


# ── the event ─────────────────────────────────────────────────────────────


class Event:
    """A sourcing event: quotes and rules, as facts."""

    def __init__(self) -> None:
        self.facts: dict[tuple, Any] = {}
        #: Things worth telling the user that do not stop the load.
        self.notes: list[dict] = []

    # ── reading ──

    @property
    def parts(self) -> list[str]:
        return sorted({k[_PART_AT[k[0]]] for k in self.facts if k[0] in _PART_AT})

    @property
    def suppliers(self) -> list[str]:
        return sorted({k[_SUPPLIER_AT[k[0]]] for k in self.facts if k[0] in _SUPPLIER_AT})

    def quotes(self, supplier: Optional[str] = None, part: Optional[str] = None) -> list[tuple[str, str]]:
        """(supplier, part) pairs that carry a price."""
        return sorted({
            (k[1], k[2]) for k in self.facts
            if k[0] in ("cost", "tier") and supplier in (None, k[1]) and part in (None, k[2])
        })

    def without_demand(self) -> list[str]:
        """Parts someone quoted on that nobody says how many to buy of."""
        return sorted({p for _, p in self.quotes()} - {k[1] for k in self.facts if k[0] == "demand"})

    def copy(self) -> "Event":
        twin = Event()
        twin.facts, twin.notes = dict(self.facts), list(self.notes)
        return twin

    # ── the engine's view ──

    def money_scale(self) -> int:
        """Smallest power of ten that makes every price a whole number."""
        scale = 1
        for key, value in self.facts.items():
            if key[0] in _MONEY_FACTS:
                while scale < 10**9 and (value * scale).denominator != 1:
                    scale *= 10
        return scale

    def row(self, key: tuple, scale: int) -> list:
        """One fact as the engine wants it: [name, args...]."""
        name, value = key[0], self.facts[key]
        if name in ("dual_source", "certification", "required_cert"):
            return list(key)
        if name == "rebate":
            return [*key, int(value[0]), int(value[1] * PPM)]
        if name in _MONEY_FACTS:
            return [*key, value * scale]
        if name in _PCT_FACTS:
            return [*key, value * PPM]
        return [*key, value]

    def rows(self) -> list[list]:
        scale = self.money_scale()
        return [["money_scale", scale], *(self.row(k, scale) for k in self.facts)]

    def edits_to(self, other: "Event") -> list[list]:
        """What turns this event's facts, already loaded, into `other`'s."""
        scale = self.money_scale()
        edits: list[list] = []
        for key in self.facts:
            if key not in other.facts:
                width = {"rebate": 2, "dual_source": 0, "certification": 0, "required_cert": 0}.get(key[0], 1)
                edits.append(["del", *key, *["*"] * width])
        for key, value in other.facts.items():
            if key not in self.facts:
                edits.append(["add", *other.row(key, scale)])
            elif self.facts[key] != value:
                edits.append(["set", *other.row(key, scale)])
        return edits

    # ── writing ──

    def put(self, column: str, value: Any, supplier: Optional[str], part: Optional[str]) -> None:
        """Store one column's value under the right key."""
        if column in ("required_certs", "certifications"):
            name, owner = ("required_cert", part) if column == "required_certs" else ("certification", supplier)
            for key in [k for k in self.facts if k[:2] == (name, owner)]:
                del self.facts[key]
            for item in value or ():
                self.facts[(name, owner, item)] = True
            return
        if column == "dual_source":
            self.facts.pop(("dual_source", part), None)
            if value:
                self.facts[("dual_source", part)] = True
            return
        if column in ("unit_cost", "price_breaks"):
            for key in [k for k in self.facts if k[0] in ("cost", "tier") and k[1:3] == (supplier, part)]:
                del self.facts[key]
            if column == "price_breaks" and value:
                for start, price in value.items():
                    self.facts[("tier", supplier, part, max(1, start))] = price
                return
        key = self.key(column, supplier, part)
        if value is None:
            self.facts.pop(key, None)
        else:
            self.facts[key] = value

    def key(self, column: str, supplier: Optional[str], part: Optional[str]) -> tuple:
        name, scope = _FACT.get(column, column), COLUMNS[column].scope
        if scope == "pair":
            return (name, part, supplier) if name in _PART_FIRST else (name, supplier, part)
        if scope == "part":
            return (name, part)
        if scope == "supplier":
            return (name, supplier)
        if scope == "region":
            return (name, self.facts[("region", supplier)])
        if scope == "route":
            return (name, self.facts[("supplier_route", supplier)])
        return (name,)

    def drop(self, supplier: Optional[str] = None, part: Optional[str] = None) -> None:
        """Remove a supplier, a part, or one supplier's quote on one part."""
        for key in list(self.facts):
            hit_s = key[0] in _SUPPLIER_AT and key[_SUPPLIER_AT[key[0]]] == supplier
            hit_p = key[0] in _PART_AT and key[_PART_AT[key[0]]] == part
            if (hit_s or supplier is None) and (hit_p or part is None):
                del self.facts[key]

    def note(self, message: str, severity: str = "warning") -> None:
        self.notes.append({"kind": "input", "severity": severity, "message": message})


# ── from a table ──────────────────────────────────────────────────────────


def event_from_table(table: Table) -> Event:
    """
    Read a table into an event.

    Raises:
        DataError: a cell cannot be read, or two rows contradict each other.
    """
    event = Event()
    names = _match_headings(table, event)
    seen: dict[tuple, tuple[Any, int]] = {}
    tiers: dict[tuple[str, str], dict[int, tuple[Fraction, int]]] = {}
    periods: dict[tuple, tuple[Any, int]] = {}
    word = table.row_word
    no_bids = 0

    def fail(line: int, message: str) -> None:
        raise DataError(f"{table.source}, {word} {line}: {message}")

    def once(store: dict, key: tuple, value: Any, line: int, what: str) -> None:
        if key in store and store[key][0] != value:
            fail(line, f"{what} is {_show(value)} here but {_show(store[key][0])} on {word} "
                       f"{store[key][1]}. Make them agree.")
        store.setdefault(key, (value, line))

    for line, cells in table.rows:
        row: dict[str, Any] = {}
        for heading, text in cells.items():
            column = names.get(heading)
            text = text.strip()
            if column is None or not text:
                continue
            if column in ("unit_cost", "price_breaks") and _key(text) in _NO_BID:
                no_bids += 1
                continue
            try:
                row[column] = parse(column, text, table.decimal_comma)
            except ValueError as exc:
                who = "/".join(cells.get(h, "?") for h, c in names.items() if c in ("supplier", "part"))
                fail(line, f"{column} for {who[:200]} is {text[:80]!r}, which {exc}.")
        part, supplier = row.pop("part", None), row.pop("supplier", None)
        if part and not supplier and (not row or _TOTAL.match(part)):
            event.note(f"{word.capitalize()} {line} ({part!r}) names no supplier, so it was read as a total or a "
                       f"remark and left out.", "info")
            continue
        if not part or not supplier:
            fail(line, f"the {'part' if not part else 'supplier'} is missing.")
        _check_row(row, lambda message, line=line: fail(line, message))

        if "region" not in row and ("fx_rate" in row or "logistics_cost" in row):
            row["region"] = supplier  # rates given per supplier rather than per region

        period = row.pop("period", None)
        price, start, breaks = row.pop("unit_cost", None), row.pop("tier_from", None), row.pop("price_breaks", None)
        if breaks and price is not None and price != breaks.get(min(breaks)):
            fail(line, "give either unit_cost or price_breaks for a quote, not both.")
        for at, cost in (breaks or ({} if price is None else {int(start or 0): price})).items():
            held = tiers.setdefault((supplier, part), {})
            at = 0 if at <= 1 else at
            if at in held and held[at][0] != cost:
                which = f"from {at} units" if at else "price"
                fail(line, f"{supplier} quotes {part} at {_show(cost)} here but {_show(held[at][0])} on {word} "
                           f"{held[at][1]} for the same {which}. "
                           + ("Prices that change by period are not supported."
                              if period is not None else "For volume pricing, add a tier_from column."))
            held.setdefault(at, (cost, line))

        if period is not None:
            slot = int(period)
            if "demand" in row:
                once(periods, ("period_demand", part, slot), row.pop("demand"), line, f"demand for {part} in period {slot}")
            once(periods, ("period_capacity", supplier, part, slot), row.pop("capacity", None), line,
                 f"{supplier}'s capacity on {part} in period {slot}")

        # Regions and routes come first: rates and ceilings are stored under them.
        for column in sorted(row, key=lambda c: COLUMNS[c].scope in ("region", "route")):
            value = row[column]
            if column in ("rebate_threshold", "rebate_pct"):
                once(seen, (column, supplier), value, line, f"{column} for {supplier}")
                continue
            if COLUMNS[column].scope == "route" and ("supplier_route", supplier) not in event.facts:
                fail(line, f"{column} is filled in but route is empty.")
            key = event.key(column, supplier, part)
            once(seen, key, value, line, f"{column} for {'/'.join(map(str, key[1:])) or 'the event'}")
            event.put(column, value, supplier, part)

    if no_bids:
        event.note(f"{no_bids} quote{'s are' if no_bids > 1 else ' is'} marked as no bid and left out.", "info")
    for (supplier, part), held in tiers.items():
        if set(held) == {0}:
            event.facts[("cost", supplier, part)] = held[0][0]
        else:
            for at, (cost, _) in held.items():
                event.facts[("tier", supplier, part, max(1, at))] = cost
    _finish_rebates(event, seen, table)
    _finish_periods(event, periods, table)
    for part in [k[1] for k, v in event.facts.items() if k[0] == "demand" and v == 0]:
        event.drop(part=part)
        event.note(f"{part} has a demand of zero, so it is left out.")
    _look_twice(event)
    _look_alike(event)
    return event


#: What people type in the price of a supplier who did not quote.
_NO_BID = {"", "no_bid", "nobid", "no_quote", "nb", "nq", "n_a", "na", "none", "declined"}
_TOTAL = re.compile(r"(grand |sub[- ]?)?(total|sum)\b", re.I)


def _show(value: Any) -> str:
    if isinstance(value, Fraction):
        return f"{float(value):,.10g}" if value.denominator != 1 else f"{value.numerator:,}"
    if value is None:
        return "empty"
    if isinstance(value, tuple):
        return ";".join(value)
    return {True: "yes", False: "no"}.get(value, str(value)) if isinstance(value, bool) else str(value)


#: Columns that quote files often have and no rule needs.
_HARMLESS = {"description", "part_description", "part_name", "comment", "comments", "note", "notes", "remark", "remarks",
             "currency", "uom", "unit", "category", "contact", "country", "date", "status", "incoterm", "incoterms"}


def _match_headings(table: Table, event: Event) -> dict[str, str]:
    names: dict[str, str] = {}
    taken: dict[str, str] = {}
    exact = {h: _key(h) for h in table.headings}
    _one_currency(table)
    # A column's own name beats another heading that merely means the same.
    for heading in sorted(table.headings, key=lambda h: exact[h] not in COLUMNS):
        column = canonical(heading)
        if column is None:
            hint = "" if exact[heading] in _HARMLESS else closest(exact[heading], [*COLUMNS, *_ALIASES])
            event.note(f"The column {heading!r} is not one P2CLPFD uses, so it was ignored.{hint}",
                       "warning" if hint else "info")
        elif column in taken:
            if exact[heading] == column:
                raise DataError(f"{table.source} has two columns called {heading}")
            event.note(f"The column {heading!r} was ignored because {taken[column]!r} already gives {column}.")
        else:
            names[heading], taken[column] = column, heading
    missing = [c for c in ("part", "supplier") if c not in taken]
    if missing:
        raise DataError(
            f"{table.source} is not a sourcing file: it needs {' and '.join(missing)} "
            f"column{'s' if len(missing) > 1 else ''} (found: {', '.join(table.headings) or 'nothing'}). "
            f"It needs one row per quote. If each supplier has a column of its own, turn those into rows first"
        )
    shares = [h for h, c in names.items() if c in ("share_min", "share_max", "global_share_cap", "route_share_cap")]
    for heading in shares:
        values = [cells[heading] for _, cells in table.rows if cells.get(heading, "").strip()]
        try:
            found = [number(v, table.decimal_comma) for v in values if not v.endswith("%")]
        except ValueError:
            continue  # reported with its line when the row is read
        if found and max(found) <= 1 and any(v.denominator != 1 for v in found):
            raise DataError(f"{table.source}: {heading} looks like fractions. Write 30 or 30%, not 0.3.")
    return names


def _one_currency(table: Table) -> None:
    """Adding euros to dollars gives a confident wrong total, so refuse."""
    found: dict[str, int] = {}
    for line, cells in table.rows:
        for heading, text in cells.items():
            if _key(heading) in ("currency", "ccy", "curr"):
                marks = [text.upper()] if text else []
            elif canonical(heading) and COLUMNS[canonical(heading)].kind in ("money", "signed_money"):
                marks = [c for c in text if c in _CURRENCY]
            else:
                continue
            for mark in marks:
                found.setdefault(_SYMBOLS.get(mark, mark), line)
    if len(found) > 1:
        where = " and ".join(f"{mark} ({table.row_word} {line})" for mark, line in list(found.items())[:2])
        raise DataError(f"{table.source} mixes currencies: {where}. Convert every price to one currency first.")


def _check_row(row: dict[str, Any], fail: Any) -> None:
    for column in ("share_min", "share_max", "global_share_cap", "route_share_cap", "rebate_pct", "min_otif"):
        if row.get(column, 0) > 100:
            fail(f"{column} is {_show(row[column])}%, which is more than 100%.")
    step = row.get("share_increment")
    if step is not None and (step <= 0 or (100 / step).denominator != 1):
        fail(f"share_increment is {_show(step)}, which does not divide 100. Use a step such as 5, 10 or 25.")
    if row.get("fx_rate") == 0:
        fail("fx_rate is 0, which would make every price free. 100 means no change.")
    if "tier_from" in row and "unit_cost" not in row:
        fail("tier_from is filled in but unit_cost is empty.")


def _finish_rebates(event: Event, seen: dict, table: Table) -> None:
    given = {k[1]: line for k, (_, line) in seen.items() if k[0] in ("rebate_threshold", "rebate_pct")}
    for supplier, line in given.items():
        threshold, pct = seen.get(("rebate_threshold", supplier)), seen.get(("rebate_pct", supplier))
        if threshold is None or pct is None:
            missing = "rebate_threshold" if threshold is None else "rebate_pct"
            raise DataError(f"{table.source}, {table.row_word} {line}: the rebate for {supplier} has no {missing}.")
        if pct[0] > 0:
            event.facts[("rebate", supplier)] = (threshold[0], pct[0])


def _finish_periods(event: Event, periods: dict, table: Table) -> None:
    if not periods:
        return
    every = sorted({k[-1] for k in periods})
    totals: dict[str, Fraction] = {}
    for key, (value, _) in periods.items():
        if key[0] == "period_demand":
            event.facts[key] = value
            totals[key[1]] = totals.get(key[1], Fraction(0)) + value
    for part, total in totals.items():
        if ("demand", part) in event.facts:
            raise DataError(f"{table.source}: {part} has demand both with and without a period.")
        event.facts[("demand", part)] = total
    for supplier, part in {(k[1], k[2]) for k in periods if k[0] == "period_capacity"}:
        # A supplier with no row for a period made no offer in it.
        offers = [periods.get(("period_capacity", supplier, part, t), (Fraction(0), 0))[0] for t in every]
        for period, most in zip(every, offers):
            if most is not None:
                event.facts[("period_capacity", supplier, part, period)] = most
        if None not in offers:
            event.facts[("capacity", supplier, part)] = sum(offers, Fraction(0))


def _look_alike(event: Event) -> None:
    """One company under two spellings is two suppliers here, each with a cap of its own."""
    # Punctuation can tell two part numbers apart, but hardly ever two companies.
    for what, names, ignored in (("supplier", event.suppliers, r"[\W_]+"), ("part", event.parts, r"\s+")):
        spelled: dict[str, list[str]] = {}
        for name in names:
            spelled.setdefault(re.sub(ignored, "", unicodedata.normalize("NFKC", name).casefold()) or name, []).append(name)
        for same in spelled.values():
            if len(same) > 1:
                event.note(f"{' and '.join(map(repr, same))} are read as different {what}s. If they are the same one, "
                           f"spell them alike: limits and totals are counted for each spelling separately.")


def _look_twice(event: Event) -> None:
    for key, value in event.facts.items():
        if key[0] == "fx_rate" and Fraction(1, 2) <= value <= 2:
            event.note(f"fx_rate for {key[1]} is {_show(value)}%, which makes prices about 100 times cheaper. "
                       f"It is a percentage: write {_show(value * 100)} for a rate of {_show(value)}.")
