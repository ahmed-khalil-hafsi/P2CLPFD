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
from dataclasses import replace
from fractions import Fraction
from typing import Any, NamedTuple, Optional

from .errors import DataError
from .safety import clean_name
from .sheet import Table

PPM = 10_000  # one percent, in parts per million


class Column(NamedTuple):
    """One column a file may have."""

    scope: str  # pair | part | supplier | region | route | group | event | period | offer
    kind: str   # name | names | units | count | days | money | signed_money | pct | flag | breaks | levels | money_levels
    help: str
    aliases: tuple[str, ...] = ()


COLUMNS: dict[str, Column] = {
    "part": Column("key", "name", "Part, item or lot being bought.",
                   ("item", "sku", "part_number", "part_no", "item_number", "item_no", "material", "material_number",
                    "lot", "component")),
    "supplier": Column("key", "name", "Supplier making the quote.",
                       ("vendor", "bidder", "manufacturer", "supplier_name", "vendor_name")),
    "demand": Column("part", "units", "Units of this part to buy. Repeat it on each of the part's rows, or fill it once.",
                     ("quantity", "qty", "volume", "annual_volume", "annual_demand", "annual_qty", "annual_quantity",
                      "yearly_volume", "yearly_qty", "yearly_quantity", "total_qty", "total_quantity", "required_qty",
                      "required_quantity", "order_qty", "order_quantity", "forecast", "eau")),
    "unit_cost": Column("pair", "money", "Quoted unit price. Decimals are fine.",
                        ("price", "unit_price", "cost", "quote", "bid", "quoted_price", "price_per_unit")),
    "tier_from": Column("pair", "units", "This row's price applies from this many units. Use one row per price break.",
                        ("price_break", "break_qty", "from_qty", "tier_qty")),
    "price_breaks": Column("pair", "breaks", "All price breaks in one cell: 1:4.20; 1000:3.90; 5000:3.60.",
                           ("tiers", "price_tiers", "volume_breaks")),
    "capacity": Column("pair", "units", "Most this supplier can deliver of this part.",
                       ("max_qty", "max_quantity", "max_capacity", "annual_capacity")),
    "moq": Column("pair", "units", "Minimum order. The supplier gets nothing or at least this much.",
                  ("min_order", "minimum_order", "min_order_qty", "min_order_quantity", "min_qty",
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
    "min_award_pct": Column("part", "pct", "Whoever is awarded any of the part gets at least this % of it. With "
                            "min_suppliers 2, it makes the second source a real one.", ("min_split_pct",)),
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
    "volume_rebates": Column("supplier", "levels", "Rebates with several levels, by total units: 10000:2; 50000:5 is 2% "
                             "off the whole bill from 10,000 units and 5% from 50,000.", ("volume_discounts",)),
    "spend_rebates": Column("supplier", "money_levels", "The same by total spend before rebates: 100000:2; 250000:4.",
                            ("spend_discounts",)),
    "spend_share_cap": Column("supplier", "pct", "Most % of the award's own spend this supplier may win. Spend is landed "
                              "cost plus one-off charges, before rebates.", ("max_spend_share",)),
    "spend_cap": Column("supplier", "money", "Most this supplier may be paid in all, before rebates.", ("max_spend",)),
    "min_total_award": Column("supplier", "money", "The supplier gets nothing or at least this much spend in all.",
                              ("min_total_spend",)),
    "group": Column("supplier", "name", "A group the supplier belongs to, such as local, diverse or incumbent.",
                    ("supplier_group",)),
    "group_share_min": Column("group", "pct", "Least % of the award's spend that goes to the supplier's group."),
    "group_share_max": Column("group", "pct", "Most % of the award's spend that goes to the supplier's group."),
    "region": Column("supplier", "name", "Region the supplier ships from."),
    "fx_rate": Column("region", "pct", "Price multiplier for the region, %. 105 adds 5%."),
    "logistics_cost": Column("region", "money", "Freight and duty per unit from the region.", ("freight",)),
    "route": Column("supplier", "name", "Shipping corridor the supplier depends on."),
    "route_capacity": Column("route", "units", "Most units the corridor can carry."),
    "route_share_cap": Column("route", "pct", "Most % of all volume allowed through the corridor."),
    "bundle": Column("offer", "name", "Names a package. This row's price holds only if the supplier wins every part they "
                     "quote under this name: all of its demand, or at least the row's moq. Their other rows still stand "
                     "on their own.", ("package", "bundle_id", "bundle_name")),
    "max_total_suppliers": Column("event", "count", "Most suppliers in the whole award.", ("max_suppliers_total",)),
    "min_otif": Column("event", "pct", "Suppliers below this on-time record are out, everywhere."),
    "period": Column("period", "count", "Period number. Demand and capacity on the row then apply to that period."),
}

_ALIASES = {alias: name for name, col in COLUMNS.items() for alias in col.aliases}

#: Column -> fact it is stored as, where the two differ.
_FACT = {
    "unit_cost": "cost", "global_share_cap": "max_global_share", "route_share_cap": "max_route_share",
    "noncost_adj": "noncost_adjustment", "route": "supplier_route", "min_award_pct": "min_award",
    "group": "supplier_group",
}

#: Rebates with levels -> what they count. Stored as one fact per level.
REBATES = {"volume_rebates": "units", "spend_rebates": "spend"}

#: What a bundle row sets for the bundle alone -> its fact.
BUNDLED = {"unit_cost": "bundle_cost", "moq": "bundle_moq", "fixed_cost": "bundle_fixed"}

#: Facts whose key starts with the part and then the supplier.
_PART_FIRST = {"share_min", "share_max"}

#: Where the supplier and the part sit in each fact's key; 0 is its name.
_SUPPLIER_AT = {n: 1 for n in (
    "cost", "tier", "capacity", "moq", "fixed_cost", "lead_time", "global_capacity", "max_global_share",
    "noncost_adjustment", "region", "rebate", "supplier_route", "otif", "certification", "period_capacity",
    "rebate_tier", "spend_cap", "spend_share_cap", "min_total_award", "supplier_group", *BUNDLED.values(),
)} | {"share_min": 2, "share_max": 2}
_PART_AT = {n: 2 for n in ("cost", "tier", "capacity", "moq", "fixed_cost", "lead_time", "period_capacity")} | {
    n: 1 for n in ("demand", "share_min", "share_max", "min_suppliers", "max_suppliers", "dual_source",
                   "min_award", "share_increment", "max_lead_time", "required_cert", "period_demand", "holding_cost")} | {
    n: 3 for n in BUNDLED.values()}

_MONEY_FACTS = {"cost", "tier", "fixed_cost", "noncost_adjustment", "logistics_cost", "holding_cost",
                "bundle_cost", "bundle_fixed", "spend_cap", "min_total_award"}
_PCT_FACTS = {"min_award", "share_min", "share_max", "share_increment", "default_increment", "max_global_share", "fx_rate",
              "max_route_share", "otif", "min_otif", "rebate_tier", "spend_share_cap", "group_share_min",
              "group_share_max"}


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
    if kind in ("levels", "money_levels"):
        return _parse_levels(text, decimal_comma, whole=kind == "levels")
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


def _parse_levels(text: str, decimal_comma: bool, whole: bool) -> dict[Fraction, Fraction]:
    """`100000:2; 250000:4%` as {from: percent}. A higher level may not give less."""
    levels: dict[Fraction, Fraction] = {}
    for piece in filter(None, (p.strip() for p in text.split(";"))):
        start, colon, pct = piece.partition(":")
        if not colon:
            raise ValueError("should look like 100000:2; 250000:4, each a total and the % off from there")
        at, off = number(start.strip().rstrip("+"), decimal_comma), number(pct.strip().removesuffix("%"), decimal_comma)
        if at < 0 or whole and at.denominator != 1:
            raise ValueError("has a level that does not start at a whole quantity" if whole else "has a negative level")
        if not 0 <= off <= 100:
            raise ValueError("has a rebate that is not between 0 and 100%")
        if at in levels:
            raise ValueError(f"lists {_show(at)} twice")
        levels[at] = Fraction(round(off * PPM), PPM)
    ordered = [levels[at] for at in sorted(levels)]
    if ordered != sorted(ordered):
        raise ValueError("gives a smaller rebate at a higher level")
    return levels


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
        #: What else the file says about a part: {"description": {part: "Valve body"}}.
        self.labels: dict[str, dict[str, str]] = {}

    # ── reading ──

    @property
    def parts(self) -> list[str]:
        return sorted({k[_PART_AT[k[0]]] for k in self.facts if k[0] in _PART_AT})

    @property
    def suppliers(self) -> list[str]:
        return sorted({k[_SUPPLIER_AT[k[0]]] for k in self.facts if k[0] in _SUPPLIER_AT})

    def quotes(self, supplier: Optional[str] = None, part: Optional[str] = None) -> list[tuple[str, str]]:
        """(supplier, part) pairs that carry a price, alone or in a bundle."""
        found = {(k[1], k[_PART_AT[k[0]]]) for k in self.facts if k[0] in ("cost", "tier", "bundle_cost")}
        return sorted((s, p) for s, p in found if supplier in (None, s) and part in (None, p))

    def bundles(self, supplier: Optional[str] = None, part: Optional[str] = None) -> list[tuple[str, str, str]]:
        """(supplier, bundle, part) of every price that is part of a bundle."""
        return sorted(k[1:] for k in self.facts
                      if k[0] == "bundle_cost" and supplier in (None, k[1]) and part in (None, k[3]))

    def without_demand(self) -> list[str]:
        """Parts someone quoted on that nobody says how many to buy of."""
        return sorted({p for _, p in self.quotes()} - {k[1] for k in self.facts if k[0] == "demand"})

    def copy(self) -> "Event":
        twin = Event()
        twin.facts, twin.notes, twin.labels = dict(self.facts), list(self.notes), self.labels
        return twin

    # ── the engine's view ──

    def money_scale(self) -> int:
        """Smallest power of ten that makes every price a whole number."""
        scale = 1
        amounts = [v for k, v in self.facts.items() if k[0] in _MONEY_FACTS]
        amounts += [k[3] for k in self.facts if k[:1] + k[2:3] == ("rebate_tier", "spend")]
        for value in amounts:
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
        if name == "rebate_tier":
            return [*_engine_key(key, scale), value * PPM]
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
                edits.append(["del", *_engine_key(key, scale), *["*"] * width])
        for key, value in other.facts.items():
            if key not in self.facts:
                edits.append(["add", *other.row(key, scale)])
            elif self.facts[key] != value:
                edits.append(["set", *other.row(key, scale)])
        return edits

    def check(self) -> None:
        """
        What no single cell can get wrong.

        Raises:
            DataError: a supplier's rebates count both units and spend.
        """
        basis: dict[str, str] = {}
        for key in self.facts:
            if key[0] in ("rebate", "rebate_tier"):
                counts = "units" if key[0] == "rebate" else key[2]
                if basis.setdefault(key[1], counts) != counts:
                    raise DataError(f"{key[1]} has rebates on units and on spend. Give one kind for a supplier")
        for supplier in basis:
            levels = sorted((k[3], v) for k, v in self.facts.items() if k[:2] == ("rebate_tier", supplier))
            if ("rebate", supplier) in self.facts:
                levels = sorted([*levels, self.facts[("rebate", supplier)]])
            if [v for _, v in levels] != sorted(v for _, v in levels):
                raise DataError(f"{supplier} gives a smaller rebate at a higher level")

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
        if column in REBATES:
            basis = REBATES[column]
            for key in [k for k in self.facts if k[:3] == ("rebate_tier", supplier, basis)]:
                del self.facts[key]
            for at, pct in (value or {}).items():
                if pct > 0:
                    self.facts[("rebate_tier", supplier, basis, at)] = pct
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
        if scope == "group":
            return (name, self.facts[("supplier_group", supplier)])
        return (name,)

    def drop(self, supplier: Optional[str] = None, part: Optional[str] = None) -> None:
        """
        Remove a supplier, a part, or one supplier's quote on one part.

        A bundle that loses a part goes with it: its prices were for all of it.
        """
        broken = {(s, b) for s, b, _ in self.bundles(supplier, part)}
        for key in [k for k in self.facts if k[0] in BUNDLED.values() and k[1:3] in broken]:
            del self.facts[key]
        for key in list(self.facts):
            hit_s = key[0] in _SUPPLIER_AT and key[_SUPPLIER_AT[key[0]]] == supplier
            hit_p = key[0] in _PART_AT and key[_PART_AT[key[0]]] == part
            if (hit_s or supplier is None) and (hit_p or part is None):
                del self.facts[key]

    def rename(self, what: str, old: str, new: str) -> None:
        """
        Give a supplier or a part another name, joining it to one that has it.

        Raises:
            DataError: both names hold the same thing with different values.
        """
        at = _SUPPLIER_AT if what == "supplier" else _PART_AT
        both = {(k[1], k[2]) for k in self.facts if k[0] in ("cost", "tier")}
        mine = {p if what == "supplier" else s for s, p in both if old == (s if what == "supplier" else p)}
        theirs = {p if what == "supplier" else s for s, p in both if new == (s if what == "supplier" else p)}
        if mine & theirs:
            raise DataError(f"{old} and {new} both have a quote for {sorted(mine & theirs)[0]}, so they cannot be "
                            f"joined. Exclude one of the two quotes first")
        renamed: dict[tuple, Any] = {}
        for key, value in self.facts.items():
            if at.get(key[0]) and key[at[key[0]]] == old:
                key = tuple(new if i == at[key[0]] else k for i, k in enumerate(key))
            if renamed.setdefault(key, value) != value:
                raise DataError(f"{old} and {new} have different values for {key[0].replace('_', ' ')}. "
                                f"Make them agree first")
        self.facts = renamed

    def note(self, message: str, severity: str = "warning", kind: str = "input", **detail: Any) -> None:
        self.notes.append({"kind": kind, "severity": severity, "message": message, **detail})


def _engine_key(key: tuple, scale: int) -> tuple:
    """A fact's key as the engine has it: a level of spend is money too."""
    return (*key[:3], key[3] * scale) if key[:1] + key[2:3] == ("rebate_tier", "spend") else key


#: Rules kept under the name of what a supplier belongs to, and how that is given.
_UNDER = {"route": ("supplier_route", "route"), "group": ("supplier_group", "group")}
#: Columns to read first, because other columns are stored under them.
_FIRST = ("region", "route", "group")


# ── from a table ──────────────────────────────────────────────────────────


def event_from_table(table: Table) -> Event:
    """
    Read a table into an event.

    Raises:
        DataError: a cell cannot be read, or two rows contradict each other.
    """
    event = Event()
    table = _one_row_per_quote(table, event)
    names = _match_headings(table, event)
    _note_asides(table, event)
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
        for heading, text in cells.items():
            if heading not in names and text.strip():
                event.labels.setdefault(_key(heading), {}).setdefault(part, text.strip())
        _check_row(row, lambda message, line=line: fail(line, message))

        if "region" not in row and ("fx_rate" in row or "logistics_cost" in row):
            row["region"] = supplier  # rates given per supplier rather than per region

        period = row.pop("period", None)
        bundle = row.pop("bundle", None)
        if bundle is not None:
            if period is not None or "tier_from" in row or "price_breaks" in row:
                fail(line, "a bundle row takes one unit_cost, without price breaks or periods.")
            if "unit_cost" not in row:
                fail(line, f"the bundle {bundle} has no unit_cost for {part}.")
            for column in [c for c in row if c in BUNDLED]:
                key = (BUNDLED[column], supplier, bundle, part)
                once(seen, key, row[column], line, f"{column} for {supplier}/{part} in bundle {bundle}")
                event.facts[key] = row.pop(column)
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

        # Regions, routes and groups come first: other columns are stored under them.
        for column in sorted(row, key=lambda c: COLUMNS[c].scope in _FIRST):
            value = row[column]
            if column in ("rebate_threshold", "rebate_pct"):
                once(seen, (column, supplier), value, line, f"{column} for {supplier}")
                continue
            fact, given = _UNDER.get(COLUMNS[column].scope, (None, None))
            if fact and (fact, supplier) not in event.facts:
                fail(line, f"{column} is filled in but {given} is empty.")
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
    try:
        event.check()
    except DataError as exc:
        raise DataError(f"{table.source}: {exc}.") from None
    _look_twice(event)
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
    if isinstance(value, dict):
        return "; ".join(f"{_show(k)}:{_show(v)}" for k, v in value.items())
    return {True: "yes", False: "no"}.get(value, str(value)) if isinstance(value, bool) else str(value)


#: Columns that quote files often have and no rule needs.
_HARMLESS = {"description", "part_description", "part_name", "comment", "comments", "note", "notes", "remark", "remarks",
             "currency", "uom", "unit", "category", "contact", "country", "date", "status", "incoterm", "incoterms"}


_REMARKS = {"comment", "comments", "note", "notes", "remark", "remarks"}
#: A remark that changes what the price means.
_BASIS = re.compile(r"\b(per|pro|für|par|pour)\s+\d[\d.,]*|/\s*\d{2,}|\bper\s+(hundred|thousand|pair|set|dozen)\b|"
                    r"\bprice (unit|basis)\b", re.I)


#: What to do about such a remark, before and after someone has corrected the data.
UNSETTLED = "It was not applied: if it changes the price, correct the price."
SETTLED = "Check that the corrections cover it."


def _note_remarks(table: Table, event: Event, heading: str) -> None:
    """What the comments say. The solver cannot act on them, but a reader can."""
    said: dict[str, int] = {}
    whose: dict[int, list[str]] = {}
    for line, cells in table.rows:
        if cells.get(heading, "").strip():
            said.setdefault(cells[heading].strip(), line)
            named = [next((t.strip() for h, t in cells.items() if canonical(h) == who), "") for who in ("supplier", "part")]
            # With a column per supplier, one remark is about the whole line.
            whose[line] = named if whose.get(line, named) == named else ["", named[1]]
    basis = {text: line for text, line in said.items() if _BASIS.search(text)}
    for text, line in list(basis.items())[:5]:
        event.note(f"{table.row_word.capitalize()} {line} ({' on '.join(filter(None, whose[line]))}) has the remark "
                   f"{text!r}. {UNSETTLED}", kind="price_basis")
    rest = [f"{text!r} ({table.row_word} {line})" for text, line in said.items() if text not in basis]
    if rest:
        more = f", and {len(rest) - 8} more" if len(rest) > 8 else ""
        event.note(f"The column {heading!r} is for people, so nothing in it was applied. It says: "
                   f"{', '.join(rest[:8])}{more}.", "info", kind="remarks")


def _note_asides(table: Table, event: Event) -> None:
    """Award rules often sit on a sheet of their own. Say so rather than miss them."""
    for where, text in table.aside:
        first = " ".join(text.split())
        shown = first if len(first) <= 160 else first[:160].rsplit(" ", 1)[0] + " ..."
        if where == "above the table":
            event.note(f"The lines above the table were not applied. They say: {shown}", "info", kind="unread_text",
                       where=where, text=text)
        else:
            event.note(f"There is more {where}, and none of it was applied. If it holds award rules, this answer "
                       f"ignores them. It says: {shown}", kind="unread_sheet", where=where, text=text)


def _match_headings(table: Table, event: Event) -> dict[str, str]:
    names: dict[str, str] = {}
    taken: dict[str, str] = {}
    exact = {h: _key(h) for h in table.headings}
    _one_currency(table)
    # A column's own name beats another heading that merely means the same.
    for heading in sorted(table.headings, key=lambda h: exact[h] not in COLUMNS):
        column = canonical(heading)
        if exact[heading] in _REMARKS:
            _note_remarks(table, event, heading)
        elif column is None:
            hint = "" if exact[heading] in _HARMLESS else closest(exact[heading], [*COLUMNS, *_ALIASES])
            event.note(f"The column {heading!r} is not one P2CLPFD uses, so it was ignored.{hint}"
                       + ("" if hint else " A correction can still pick parts by it, with where."),
                       "warning" if hint else "info")
        elif column in taken:
            if exact[heading] == column:
                raise DataError(f"{table.source} has two columns called {heading}")
            event.note(f"The column {heading!r} was ignored because {taken[column]!r} already gives {column}.")
        else:
            names[heading], taken[column] = column, heading
    if "demand" not in taken:
        event.note("No column says how many units of each part to buy, so nothing can be awarded. "
                   "Name it demand or quantity.")
    missing = [c for c in ("part", "supplier") if c not in taken]
    if missing:
        raise DataError(
            f"{table.source} is not a sourcing file: it needs {' and '.join(missing)} "
            f"column{'s' if len(missing) > 1 else ''} (found: {', '.join(table.headings) or 'nothing'}). "
            f"It needs one row per quote. A sheet with a column per supplier also works, if each heading is the supplier's name"
        )
    shares = [h for h, c in names.items() if c in ("share_min", "share_max", "min_award_pct", "global_share_cap", "route_share_cap",
                                                "spend_share_cap", "group_share_min", "group_share_max")]
    for heading in shares:
        values = [cells[heading] for _, cells in table.rows if cells.get(heading, "").strip()]
        try:
            found = [number(v, table.decimal_comma) for v in values if not v.endswith("%")]
        except ValueError:
            continue  # reported with its line when the row is read
        if found and max(found) <= 1 and any(v.denominator != 1 for v in found):
            raise DataError(f"{table.source}: {heading} looks like fractions. Write 30 or 30%, not 0.3.")
    return names


#: Headings that hold a price and are not a supplier.
_NOT_A_SUPPLIER = re.compile(
    r"\b(target|budget|current|old|new|last|previous|prior|baseline|estimated?|average|avg|mean|median|min|max|minimum|"
    r"maximum|best|lowest|highest|total|sum|savings?|delta|diff|difference|variance|weight|spend|value|year|index|rank|"
    r"20\d\d|should)\b", re.I)


def _supplier_heading(heading: str) -> Optional[tuple[str, str]]:
    """"Acme - Unit Price" as ("Acme", "unit_cost"), when it reads that way."""
    words = heading.split()
    for cut in range(1, len(words)):
        for who, what in ((words[:cut], words[cut:]), (words[cut:], words[:cut])):
            column = canonical(" ".join(what).strip(" -_:/|"))
            name = " ".join(who).strip(" -_:/|()")
            if name and column and COLUMNS[column].scope == "pair" and canonical(name) is None:
                return name, column
    return None


def _one_row_per_quote(table: Table, event: Event) -> Table:
    """
    Turn a sheet with a column per supplier into one row per quote.

    Only when there is no supplier column and at least two columns hold
    prices under what can only be names. It is said out loud, because a
    column that is not a supplier would win business.
    """
    if "supplier" in map(canonical, table.headings) or "part" not in map(canonical, table.headings):
        return table
    part_heading = next(h for h in table.headings if canonical(h) == "part")
    owner: dict[str, tuple[str, str]] = {}
    for heading in table.headings:
        if canonical(heading) or _key(heading) in _HARMLESS or _NOT_A_SUPPLIER.search(heading):
            continue
        found = _supplier_heading(heading)
        if not found:
            values = [c[heading] for _, c in table.rows if c.get(heading, "").strip()]
            if values and all(_is_price(v, table.decimal_comma) for v in values):
                found = _UNIT.sub("", heading).strip(), "unit_cost"
        if found:
            owner[heading] = found
    suppliers = list(dict.fromkeys(name for name, column in owner.values() if column == "unit_cost"))
    if len(suppliers) < 2:
        return table
    owner = {h: o for h, o in owner.items() if o[0] in suppliers}
    shared = [h for h in table.headings if h not in owner]
    rows: list[tuple[int, dict[str, str]]] = []
    for line, cells in table.rows:
        common = {h: cells.get(h, "") for h in shared}
        quotes: dict[str, dict[str, str]] = {}
        for heading, (name, column) in owner.items():
            if cells.get(heading, "").strip():
                quotes.setdefault(name, {})[column] = cells[heading]
        part = cells.get(part_heading, "").strip()
        if not quotes or _TOTAL.match(part):
            if part and not _TOTAL.match(part) and any(common[h].strip() for h in shared if canonical(h) == "demand"):
                event.note(f"{table.row_word.capitalize()} {line} ({part}) has no price from anyone, so it was left out.")
            else:
                rows.append((line, {part_heading: part}))
            continue
        rows += [(line, {**common, "supplier": name, **quote}) for name, quote in quotes.items()]
    skipped = [h for h in shared if canonical(h) is None and _NOT_A_SUPPLIER.search(h) and _key(h) not in _HARMLESS]
    event.note(f"This file has a column per supplier. These were read as suppliers: {', '.join(suppliers)}."
               + (f" These were not: {', '.join(skipped)}." if skipped else "") + " Check that this is right.",
               kind="supplier_columns")
    columns = list(dict.fromkeys(column for _, column in owner.values()))
    return replace(table, headings=[*shared, "supplier", *columns], rows=rows)


def _is_price(text: str, decimal_comma: bool) -> bool:
    if _key(text) in _NO_BID:
        return True
    try:
        return number(text, decimal_comma) >= 0
    except ValueError:
        return False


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
    for column in ("share_min", "share_max", "min_award_pct", "global_share_cap", "route_share_cap", "rebate_pct", "min_otif",
                   "spend_share_cap", "group_share_min", "group_share_max"):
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


def _look_twice(event: Event) -> None:
    for key, value in event.facts.items():
        if key[0] == "fx_rate" and Fraction(1, 2) <= value <= 2:
            event.note(f"fx_rate for {key[1]} is {_show(value)}%, which makes prices about 100 times cheaper. "
                       f"It is a percentage: write {_show(value * 100)} for a rate of {_show(value)}.")


# ── things only a second look finds ───────────────────────────────────────

_LEGAL_FORM = {"ag", "as", "ab", "bv", "co", "corp", "gmbh", "inc", "kg", "limited", "llc", "ltd", "mbh", "nv", "oy",
               "plc", "pte", "sa", "sarl", "sas", "se", "spa", "sro", "srl"}


def _plain_name(name: str) -> str:
    """A company's name without case, accents, punctuation and legal form."""
    text = unicodedata.normalize("NFKD", name.casefold().replace("ß", "ss"))
    text = "".join(c for c in text if not unicodedata.combining(c))
    words = re.findall(r"\w+", re.sub(r"(?<=\b\w)\.(?=\s?\w\b)|\.", "", text))
    if len(words) > 1:
        words = [w for w in words if w not in _LEGAL_FORM] or words
    return "".join(words)


def doubts(event: Event) -> list[dict]:
    """
    Values that are legal and probably wrong: one supplier under two names,
    and prices far from everyone else's. Each is a warning, never a repair.
    """
    found: list[dict] = []

    def doubt(kind: str, message: str) -> None:
        found.append({"kind": kind, "severity": "warning", "message": message})

    quoted: dict[str, set[str]] = {}
    for supplier, part in event.quotes():
        quoted.setdefault(supplier, set()).add(part)
    # Punctuation can tell two part numbers apart, but hardly ever two companies.
    for what, names in (("supplier", sorted(quoted)), ("part", event.parts)):
        groups: dict[str, list[str]] = {}
        for name in names:
            groups.setdefault(_plain_name(name) if what == "supplier" else "".join(name.casefold().split()),
                              []).append(name)
        for same in groups.values():
            if len(same) > 1:
                doubt("same_name", f"{' and '.join(same)} look like one {what} under {len(same)} names, and were "
                                   f"treated as {len(same)}. Limits on a {what} then miss part of its volume.")
        if what == "supplier" and len(groups) <= 300:
            keys = sorted(groups)
            for i, a in enumerate(keys):
                for b in difflib.get_close_matches(a, keys[i + 1:], n=1, cutoff=0.9) if len(a) > 5 else ():
                    one, two = groups[a][0], groups[b][0]
                    if not quoted[one] & quoted[two]:
                        doubt("same_name", f"{one} and {two} may be one supplier spelled two ways. They were treated as two.")

    prices: dict[str, dict[str, Fraction]] = {}
    for key, value in event.facts.items():
        if key[0] in ("cost", "tier"):
            held = prices.setdefault(key[2], {})
            held[key[1]] = max(value, held.get(key[1], value))
    odd: list[str] = []
    for part, quotes in sorted(prices.items()):
        for supplier, value in quotes.items():
            others = sorted(v for s, v in quotes.items() if s != supplier)
            if not others or value <= 0 or len(others) == 1 and value < others[0]:
                continue
            middle = others[len(others) // 2]
            far = 5 if len(others) > 1 else 20
            if middle > 0 and not Fraction(1, far) < value / middle < far:
                times = float(value / middle if value > middle else middle / value)
                per = next((n for n in (100, 1000, 10) if n / 2 < times < n * 2), None)
                way = "above" if value > middle else "below"
                odd.append(f"{supplier} quotes {part} at {_show(value)}, about {times:,.0f} times {way} the other "
                           f"quotes" + (f". It may be a price per {per:,} units" if per and way == "above" and per > 10 else "")
                           + (". The others may be per larger units" if per and way == "below" and per > 10 else "") + ".")
    for text in odd[:5]:
        doubt("price_outlier", text)
    if len(odd) > 5:
        doubt("price_outlier", f"{len(odd) - 5} more quotes are at least 5 times above or below the others on their part.")
    return found
