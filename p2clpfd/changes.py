"""
What-ifs, written in the words of the file.

A change names who it applies to and sets columns, exactly as a row would:

    {"supplier": "TI", "part": "ABC", "unit_cost": "+10%"}
    {"supplier": "TI", "global_share_cap": 40}
    {"part": "ABC", "dual_source": false}
    {"supplier": "TI", "exclude": true}

    {"supplier": "TI Inc", "rename": "TI"}
    {"supplier": "TI", "bundle": "all valves", "unit_cost": "-3%"}
    {"group": "local", "group_share_min": 30}
    {"where": {"Description": "Valve body"}, "min_suppliers": 2}

``part`` can be a list, and ``where`` picks the parts whose row says so in
any other column of the file.

A rule on suppliers with no supplier named applies to all of them:
``{"global_share_cap": 40}``. ``None`` (or "none") lifts a rule. "+10%" moves the current value; on a column
that is itself a percentage it adds ten points. The same change can be typed
as ``supplier=TI part=ABC unit_cost=+10%``.

The older Prolog-flavoured overrides ({"set": "share(ABC,TI,70,70)"}) still work.
"""

from __future__ import annotations

import json
import re
import shlex
from fractions import Fraction
from typing import Any, Optional, Union

from .errors import DataError
from .model import BUNDLED, COLUMNS, REBATES, Event, canonical, closest, parse
from .safety import clean_name

_RELATIVE = re.compile(r"[+-]\s*\d+(\.\d+)?\s*%")
_WHO = ("supplier", "part")
_LIFT = {"none", "null", "off", "unlimited"}
#: Columns that describe a file's layout rather than a rule to change.
_NOT_CHANGEABLE = {"period", "tier_from"}


def apply(event: Event, changes: Any) -> Event:
    """
    The event after a list of changes, in order. The original is untouched.

    Raises:
        DataError: a change is malformed, or would change nothing.
    """
    if isinstance(changes, (dict, str)):
        changes = [changes]
    if not isinstance(changes, list):
        raise DataError("changes must be a list")
    result = event.copy()
    for change in changes:
        for one in parse_text(change) if isinstance(change, str) else [change]:
            if not isinstance(one, dict) or not one:
                raise DataError(f"{one!r} is not a change. Example: {_EXAMPLE}")
            if _is_legacy(one):
                _apply_legacy(result, one)
            elif "where" in one or isinstance(one.get("part"), list):
                _apply_to_group(result, one)
            else:
                _apply_one(result, one)
    result.check()
    return result


_EXAMPLE = '{"supplier": "TI", "part": "ABC", "unit_cost": "+10%"}'


# ── typed changes ─────────────────────────────────────────────────────────


def parse_text(text: str) -> list[dict]:
    """``supplier=TI unit_cost=+10%; part=ABC dual_source=no`` as changes."""
    text = text.strip()
    if text[:1] in "[{":
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise DataError(f"invalid JSON in {text!r}: {exc}") from None
        return data if isinstance(data, list) else [data]
    changes = []
    for clause in filter(None, (c.strip() for c in text.split(";"))):
        try:
            words = shlex.split(clause)
        except ValueError as exc:
            raise DataError(f"cannot read {clause!r}: {exc}") from None
        change: dict[str, Any] = {}
        for word in words:
            name, equals, value = word.partition("=")
            if not equals and name == "exclude":
                value = "yes"
            elif not equals:
                raise DataError(f"cannot read {word!r}. Write column=value, such as supplier=TI unit_cost=+10%")
            change[name] = value
        changes.append(change)
    return changes


def _apply_to_group(event: Event, change: dict) -> None:
    """One change on several parts: a list of names, or everything the file describes a certain way."""
    rest = {k: v for k, v in change.items() if k not in ("where", "part")}
    parts = change.get("part")
    if "where" in change:
        parts = [p for p in _matching(event, change["where"]) if parts is None or p in (
            parts if isinstance(parts, list) else [parts])]
    if not parts:
        raise DataError(f"no part matches {change!r}")
    supplier = _known(event, "supplier", rest.get("supplier"), rest)
    if supplier and "unit_cost" not in rest and "price_breaks" not in rest:
        # "No shafts from them" is about the shafts they quoted.
        parts = [p for p in parts if event.quotes(supplier, _known(event, "part", p, {}))]
        if not parts:
            raise DataError(f"{supplier} has no quote on any of the parts in {change!r}")
    for part in parts:
        _apply_one(event, {**rest, "part": part})


def _matching(event: Event, where: Any) -> list[str]:
    if not isinstance(where, dict) or not where:
        raise DataError(f'where must name a column and what it says, such as {{"Description": "Valve body"}}, not {where!r}')
    found = set(event.parts)
    for heading, wanted in where.items():
        column = re.sub(r"[^a-z0-9]+", "_", str(heading).lower()).strip("_")
        if column not in event.labels:
            raise DataError(f"the file has no other column called {heading!r}.{closest(column, event.labels)}"
                            + (f" It has: {', '.join(sorted(event.labels))}" if event.labels else ""))
        said = event.labels[column]
        words = {" ".join(str(w).split()).casefold() for w in (wanted if isinstance(wanted, list) else [wanted])}
        hit = {p for p, text in said.items() if " ".join(text.split()).casefold() in words}
        if not hit:
            raise DataError(f"no part has {heading} {wanted!r}.{closest(str(wanted), set(said.values()))}")
        found &= hit
    return sorted(found)


def _apply_one(event: Event, change: dict) -> None:
    fields: dict[str, Any] = {}
    exclude = False
    if "rename" in change:
        _rename(event, change)
        return
    for name, value in change.items():
        if name == "exclude":
            exclude = parse_flag(value)
            continue
        column = canonical(str(name))
        if column is None or column in _NOT_CHANGEABLE:
            raise DataError(f"{name!r} in {change!r} is not a column that can be changed.{closest(name, COLUMNS)}")
        fields[column] = value
    supplier, part = (_known(event, w, fields.pop(w, None), fields) for w in _WHO)
    if "bundle" in fields:
        _apply_to_bundle(event, str(fields.pop("bundle")), fields, supplier, part, exclude)
        return
    if exclude:
        if supplier is None and part is None:
            raise DataError("exclude needs a supplier or a part")
        # Both names are known, so a pair without a quote is already out.
        event.drop(supplier, part)
        return
    if not fields:
        raise DataError(f"{change!r} does not say what to change. Example: {_EXAMPLE}")
    if "group" in fields and supplier is None:
        _change_group(event, str(fields.pop("group")), fields)
        return
    # A supplier's region has to be known before the region's rates.
    for column in sorted(fields, key=lambda c: COLUMNS[c].scope in ("region", "route", "group")):
        _set(event, column, fields[column], supplier, part)


def _change_group(event: Event, group: str, fields: dict) -> None:
    groups = sorted({v for k, v in event.facts.items() if k[0] == "supplier_group"})
    if group not in groups:
        raise DataError(f"no supplier is in a group called {group!r}.{closest(group, groups)}")
    member = next(k[1] for k, v in event.facts.items() if k[0] == "supplier_group" and v == group)
    if not fields or any(COLUMNS[c].scope != "group" for c in fields):
        raise DataError(f"a change to group {group} sets group_share_min or group_share_max. Name a supplier to move them "
                        f"into it")
    for column, value in fields.items():
        _set(event, column, value, member, None)


def _apply_to_bundle(event: Event, bundle: str, fields: dict, supplier: Optional[str], part: Optional[str],
                     exclude: bool) -> None:
    """Change, add or drop the prices a supplier gives for a bundle."""
    if supplier is None:
        raise DataError(f"bundle {bundle} needs a supplier: the same name from another supplier is another bundle")
    held = [p for _, b, p in event.bundles(supplier, part) if b == bundle]
    if exclude:
        if not held:
            raise DataError(f"{supplier} has no bundle called {bundle!r}, so excluding it changes nothing")
        for key in [k for k in event.facts if k[0] in BUNDLED.values() and k[1:3] == (supplier, bundle)]:
            del event.facts[key]
        return
    wrong = [c for c in fields if c not in BUNDLED]
    if wrong or not fields:
        raise DataError(f"a bundle has {', '.join(BUNDLED)}{f', and {wrong[0]} is not one of them' if wrong else ''}")
    if not held:
        if part is None or "unit_cost" not in fields:
            names = [b for _, b, _ in event.bundles(supplier)]
            raise DataError(f"{supplier} has no bundle called {bundle!r}{f' with {part}' if part else ''}."
                            f"{closest(bundle, names)}")
        held = [part]
    for one in held:
        for column, value in fields.items():
            key = (BUNDLED[column], supplier, bundle, one)
            new = _moved_from(event.facts.get(key), column, value) if _is_relative(value) else _value(
                event, column, value, supplier, one)
            if new is None and column == "unit_cost":
                raise DataError(f"the price of bundle {bundle} cannot be lifted. Exclude the bundle instead")
            if new is None:
                event.facts.pop(key, None)
            else:
                event.facts[key] = new


def _is_relative(value: Any) -> bool:
    return isinstance(value, str) and bool(_RELATIVE.fullmatch(value.strip()))


def _moved_from(now: Optional[Fraction], column: str, value: str) -> Fraction:
    if now is None:
        raise DataError(f"there is no {column} to move by {value}")
    new = now * (100 + Fraction(value.replace(" ", "").rstrip("%"))) / 100
    if new < 0:
        raise DataError(f"{column} cannot fall by more than 100%")
    return Fraction(round(new)) if COLUMNS[column].kind == "units" else new


def _rename(event: Event, change: dict) -> None:
    who = [w for w in _WHO if change.get(w) is not None]
    new = str(change["rename"] or "").strip()
    if len(who) != 1 or len(change) != 2 or not new:
        raise DataError(f'{change!r} is not a rename. Example: {{"supplier": "TI Inc", "rename": "TI"}}')
    old = _known(event, who[0], change[who[0]], {})
    if old != new:
        event.rename(who[0], old, new)


def parse_flag(value: Any) -> bool:
    return value if isinstance(value, bool) else bool(parse("dual_source", str(value)))


def _known(event: Event, what: str, name: Any, fields: dict) -> Optional[str]:
    if name is None:
        return None
    try:
        name = clean_name(str(name))
    except ValueError as exc:
        raise DataError(f"the {what} {str(name)[:80]!r} {exc}") from None
    names = event.suppliers if what == "supplier" else event.parts
    if name in names:
        return name
    same = [n for n in names if n.lower() == name.lower()]
    if len(same) == 1:
        return same[0]
    if what == "supplier" and ("unit_cost" in fields or "price_breaks" in fields):
        return name  # a new quote
    raise DataError(f"there is no {what} called {name!r}.{closest(name, names)}")


def _set(event: Event, column: str, value: Any, supplier: Optional[str], part: Optional[str]) -> None:
    if column == "unit_cost" and _is_relative(value):
        # A price that moves by a percentage moves in the supplier's bundles too.
        in_bundles = event.bundles(supplier, part)
        for who_s, bundle, who_p in in_bundles:
            key = ("bundle_cost", who_s, bundle, who_p)
            event.facts[key] = _moved_from(event.facts[key], column, value)
        only = {(s, p) for s, _, p in in_bundles} - {(k[1], k[2]) for k in event.facts if k[0] in ("cost", "tier")}
    else:
        only = set()
    for who_s, who_p in _targets(event, column, supplier, part):
        if (who_s, who_p) in only:
            continue
        new = _value(event, column, value, who_s, who_p)
        if column == "share_increment" and new is not None and (new <= 0 or (100 / new).denominator != 1):
            raise DataError(f"share_increment must divide 100, and {float(new):g} does not")
        if column == "dual_source" and new is False and event.facts.get(("min_suppliers", who_p)) == 2:
            event.put("min_suppliers", None, None, who_p)  # the same rule, written the other way
        # Moving a tiered price moves every break.
        event.put("price_breaks" if column == "unit_cost" and isinstance(new, dict) else column, new, who_s, who_p)


def _targets(event: Event, column: str, supplier: Optional[str], part: Optional[str]) -> list[tuple]:
    scope = COLUMNS[column].scope
    if scope == "pair":
        pairs = event.quotes(supplier, part)
        if pairs:
            return pairs
        if supplier and part and column in ("unit_cost", "price_breaks"):
            return [(supplier, part)]
        raise DataError(f"nobody matching supplier={supplier or 'any'} part={part or 'any'} has a quote to change")
    if scope == "part":
        if supplier:
            raise DataError(f"{column} is a rule on a part, not on a supplier. Leave the supplier out")
        parts = [part] if part else sorted({p for _, p in event.quotes()})
        return [(None, p) for p in parts]
    if scope in ("supplier", "region", "route", "group"):
        if part:
            raise DataError(f"{column} applies to a supplier across all parts. Leave the part out")
        if not supplier:
            if scope != "supplier" or column in ("region", "route", "group"):
                raise DataError(f"{column} needs a supplier")
            return [(s, None) for s in event.suppliers if event.quotes(s)]
        if scope == "region" and ("region", supplier) not in event.facts:
            event.facts[("region", supplier)] = supplier
        if scope == "route" and ("supplier_route", supplier) not in event.facts:
            raise DataError(f"{supplier} is not on a route, so {column} has nothing to apply to")
        if scope == "group" and ("supplier_group", supplier) not in event.facts:
            raise DataError(f"{supplier} is not in a group, so {column} has nothing to apply to")
        return [(supplier, None)]
    return [(None, None)]


def _value(event: Event, column: str, value: Any, supplier: Optional[str], part: Optional[str]) -> Any:
    if value is None or isinstance(value, str) and value.strip().lower() in _LIFT:
        if column == "demand":
            raise DataError("demand cannot be lifted. Exclude the part instead")
        return None
    text = ("yes" if value else "no") if isinstance(value, bool) else str(value).strip()
    if _RELATIVE.fullmatch(text):
        return _moved(event, column, Fraction(text.replace(" ", "").rstrip("%")), supplier, part)
    try:
        return parse(column, text)
    except ValueError as exc:
        raise DataError(f"{column} = {text!r} {exc}") from None


def _moved(event: Event, column: str, pct: Fraction, supplier: Optional[str], part: Optional[str]) -> Any:
    kind = COLUMNS[column].kind
    if column in ("rebate_threshold", "rebate_pct", *REBATES):
        raise DataError(f"give {column} a plain value, not a relative one")
    if column == "unit_cost":
        breaks = {k[3]: v for k, v in event.facts.items() if k[:3] == ("tier", supplier, part)}
        if breaks:
            return {at: cost * (100 + pct) / 100 for at, cost in breaks.items()}
    try:
        now = event.facts[event.key(column, supplier, part)]
    except KeyError:
        who = "/".join(filter(None, (supplier, part))) or "this event"
        raise DataError(f"{who} has no {column} to move by {float(pct):+g}%") from None
    if kind == "pct":
        return max(Fraction(0), now + pct)
    if kind not in ("units", "money", "signed_money", "days", "count"):
        raise DataError(f"{column} is not a number, so it cannot move by a percentage")
    new = now * (100 + pct) / 100
    if new < 0 and kind != "signed_money":
        raise DataError(f"{column} cannot fall by more than 100%")
    return new if "money" in kind else Fraction(round(new))


# ── the older form ────────────────────────────────────────────────────────

_LEGACY_KEYS = {"set", "remove", "cost_delta", "demand_delta"}

#: Prolog fact -> (what each argument is, column). `V` marks the value.
_LEGACY = {
    "demand": ("P V", "demand"), "cost": ("S P V", "unit_cost"), "capacity": ("S P V", "capacity"),
    "moq": ("S P V", "moq"), "fixed_cost": ("S P V", "fixed_cost"), "lead_time": ("S P V", "lead_time"),
    "min_suppliers": ("P V", "min_suppliers"), "max_suppliers": ("P V", "max_suppliers"),
    "dual_source": ("P", "dual_source"), "max_lead_time": ("P V", "max_lead_time"),
    "share_increment": ("P V", "share_increment"), "global_capacity": ("S V", "global_capacity"),
    "max_global_share": ("S V", "global_share_cap"), "noncost_adjustment": ("S V", "noncost_adj"),
    "otif": ("S V", "otif"), "min_otif": ("V", "min_otif"), "supplier_route": ("S V", "route"),
    "region": ("S V", "region"), "holding_cost": ("P V", "holding_cost"),
}
_BY_NAME = {"fx_rate": "fx_rate", "logistics_cost": "logistics_cost",
            "route_capacity": "route_capacity", "max_route_share": "max_route_share"}


def _is_legacy(change: dict) -> bool:
    return bool(_LEGACY_KEYS & set(change))


def _apply_legacy(event: Event, change: dict) -> None:
    if len(change) != 1:
        raise DataError(f"{change!r} is not an override: use one of {', '.join(sorted(_LEGACY_KEYS))} at a time")
    (kind, value), = change.items()
    if kind in ("cost_delta", "demand_delta"):
        size = 3 if kind == "cost_delta" else 2
        if not isinstance(value, list) or len(value) != size:
            raise DataError(f"{kind} needs {'[supplier, part, percent]' if size == 3 else '[part, percent]'}, got {value!r}")
        *who, pct = value
        try:
            amount = Fraction(str(pct).strip().rstrip("%"))
        except ValueError:
            raise DataError(f"{kind} needs a percent, got {pct!r}") from None
        text = f"{float(amount):+.10g}%"
        target = dict(zip(("supplier", "part") if size == 3 else ("part",), who))
        _apply_one(event, {**target, ("unit_cost" if size == 3 else "demand"): text})
        return
    if not isinstance(value, str):
        raise DataError(f"{kind} needs a fact as text, such as \"share(ABC,TI,70,70)\", got {value!r}")
    name, args = _term(kind, value)
    if kind == "set":
        _legacy_set(event, name, args, value)
    else:
        _legacy_remove(event, name, args, value)


def _term(kind: str, text: str) -> tuple[str, list[str]]:
    match = re.fullmatch(r"\s*([a-z]\w*)\s*\((.*)\)\s*\.?\s*", text, re.S)
    args = re.findall(r"\s*('(?:[^']|'')*'|\"[^\"]*\"|[^,'\"]+?)\s*(?:,|$)", match.group(2)) if match else []
    if not match or not args or ", ".join(args).count("(") != ", ".join(args).count(")"):
        raise DataError(f"{kind} needs a fact as text, such as \"share(ABC,TI,70,70)\", got {text!r}")
    return match.group(1), [a[1:-1].replace("''", "'") if a[0] in "'\"" else a for a in args]


def _legacy_shape(name: str, args: list[str], text: str) -> tuple[dict, str, Optional[str]]:
    if name not in _LEGACY:
        raise DataError(f"{text!r}: {name} is not a rule that can be changed.{closest(name, [*_LEGACY, 'share', 'rebate'])}")
    shape, column = _LEGACY[name]
    roles = shape.split()
    if len(args) != len(roles):
        raise DataError(f"{text!r}: {name} takes {len(roles)} value{'s' if len(roles) > 1 else ''}, not {len(args)}")
    given = dict(zip(roles, args))
    who = {w: given[r] for r, w in (("S", "supplier"), ("P", "part")) if r in given and given[r] != "_"}
    return who, column, given.get("V")


def _legacy_set(event: Event, name: str, args: list[str], text: str) -> None:
    if name == "share" and len(args) == 4:
        part, supplier, low, high = args
        _apply_one(event, {"part": part, "supplier": supplier, "share_min": low, "share_max": high})
    elif name == "rebate" and len(args) == 3:
        supplier = _known(event, "supplier", args[0], {})
        event.facts[("rebate", supplier)] = (_read("rebate_threshold", args[1]), _read("rebate_pct", args[2]))
    elif name in _BY_NAME and len(args) == 2:
        column = {"max_route_share": "route_share_cap"}.get(name, name)
        event.facts[(name, args[0])] = _read(column, args[1])
    else:
        who, column, value = _legacy_shape(name, args, text)
        _apply_one(event, {**who, column: "yes" if value is None else value})


def _read(column: str, text: str) -> Any:
    try:
        return parse(column, text)
    except ValueError as exc:
        raise DataError(f"{column} = {text!r} {exc}") from None


def _legacy_remove(event: Event, name: str, args: list[str], text: str) -> None:
    """Drop every fact the template matches. `_` matches anything."""
    if name == "share":
        name_keys = [k for k in event.facts if k[0] in ("share_min", "share_max")]
        args = args[:2]
    else:
        if name not in _LEGACY and name not in _BY_NAME and name != "rebate":
            _legacy_shape(name, args, text)  # raises, with a suggestion
        name_keys = [k for k in event.facts if k[0] == name or (name == "cost" and k[0] == "tier")]
    try:
        args = [a if a == "_" else clean_name(a) for a in args]
    except ValueError as exc:
        raise DataError(f"{text!r}: a name in it {exc}") from None
    for key in name_keys:
        values = [*key[1:]][: len(args)]
        if all(a == "_" or a == str(v) for a, v in zip(args, values)):
            del event.facts[key]


def scenarios(raw: Union[list, dict]) -> list[dict]:
    """
    Normalise a list of what-ifs to ``{"name", "changes"}``.

    Raises:
        DataError: something in it is not a scenario.
    """
    if isinstance(raw, dict):
        raw = raw.get("scenarios", [raw])
    if not isinstance(raw, list) or not raw:
        raise DataError('scenarios must be a list such as [{"name": "TI +10%", "changes": ["supplier=TI unit_cost=+10%"]}]')
    out, names = [], set()
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict) or "name" not in item:
            raise DataError(f"scenario {i} needs a name")
        name = str(item["name"])
        if name in names:
            raise DataError(f"two scenarios are called {name!r}")
        names.add(name)
        unknown = set(item) - {"name", "changes", "overrides"}
        if unknown:
            raise DataError(f"scenario {name!r} has an unknown key {sorted(unknown)[0]!r}. Use name and changes")
        out.append({"name": name, "changes": item.get("changes") or item.get("overrides") or []})
    return out
