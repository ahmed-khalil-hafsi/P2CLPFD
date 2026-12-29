# Technical reference

[Columns](#columns) · [Python API](#python-api) · [What-ifs](#what-ifs) · [Checking an award later](#checking-an-award-later) · [How it is built](#how-it-is-built) ·
[How the engine works](#how-the-engine-works) · [Tests](#tests)

## Columns

One row per supplier and part. `part`, `supplier`, `demand` and `unit_cost` are required. Capitals, spaces and
underscores in headings do not matter. Something true of the whole part or supplier can be written on one of its rows or
on all of them, but two different values are an error.

| Column | Applies to | Meaning | Also read as |
|---|---|---|---|
| part | names the quote | Part, item or lot being bought. | item, sku, part_number, part_no, item_number, item_no, material, material_number, lot, component |
| supplier | names the quote | Supplier making the quote. | vendor, bidder, manufacturer, supplier_name, vendor_name |
| demand | the part | Units of this part to buy. Repeat it on each of the part's rows, or fill it once. | quantity, qty, volume, annual_volume, annual_demand, annual_qty, annual_quantity, yearly_volume, yearly_qty, yearly_quantity, total_qty, total_quantity, required_qty, required_quantity, order_qty, order_quantity, forecast, eau |
| unit_cost | this supplier on this part | Quoted unit price. Decimals are fine. | price, unit_price, cost, quote, bid, quoted_price, price_per_unit |
| tier_from | this supplier on this part | This row's price applies from this many units. Use one row per price break. | price_break, break_qty, from_qty, tier_qty |
| price_breaks | this supplier on this part | All price breaks in one cell: 1:4.20; 1000:3.90; 5000:3.60. | tiers, price_tiers, volume_breaks |
| capacity | this supplier on this part | Most this supplier can deliver of this part. | max_qty, max_quantity, max_capacity, annual_capacity |
| moq | this supplier on this part | Minimum order. The supplier gets nothing or at least this much. | min_order, minimum_order, min_order_qty, min_order_quantity, min_qty, minimum_order_qty, minimum_order_quantity |
| share_min | this supplier on this part | Least % of the part this supplier must win. Above 0 it guarantees them a place. | min_share |
| share_max | this supplier on this part | Most % of the part this supplier may win. | max_share |
| fixed_cost | this supplier on this part | One-off charge if the supplier is awarded the part, such as tooling. | tooling, tooling_cost, nre, setup_cost, one_off_cost |
| lead_time | this supplier on this part | Quoted lead time in days. | lead_time_days |
| min_suppliers | the part | Split the part across at least this many suppliers. |  |
| max_suppliers | the part | Split the part across at most this many suppliers. |  |
| dual_source | the part | yes means at least two suppliers. | dual_sourcing |
| max_lead_time | the part | Suppliers slower than this are out. |  |
| min_award_pct | the part | Whoever is awarded any of the part gets at least this % of it. With min_suppliers 2, it makes the second source a real one. | min_split_pct |
| share_increment | the part | Award in steps of this % of demand. Must divide 100. | award_step |
| required_certs | the part | Certificates a supplier must hold, separated by semicolons. | required_certifications |
| holding_cost | the part | Cost of carrying one unit into the next period. |  |
| noncost_adj | the supplier, everywhere | Added to every unit's cost for quality or risk. May be negative. | noncost_adjustment |
| global_capacity | the supplier, everywhere | Most this supplier can deliver across all parts. | total_capacity |
| global_share_cap | the supplier, everywhere | Most % of all volume this supplier may win. | max_global_share |
| otif | the supplier, everywhere | Supplier's on-time-in-full record, %. |  |
| certifications | the supplier, everywhere | Certificates the supplier holds, separated by semicolons. | certs |
| rebate_threshold | the supplier, everywhere | Total units that earn the rebate. |  |
| rebate_pct | the supplier, everywhere | % off the supplier's whole spend once the threshold is reached. |  |
| volume_rebates | the supplier, everywhere | Rebates with several levels, by total units: 10000:2; 50000:5 is 2% off the whole bill from 10,000 units and 5% from 50,000. | volume_discounts |
| spend_rebates | the supplier, everywhere | The same by total spend before rebates: 100000:2; 250000:4. | spend_discounts |
| spend_share_cap | the supplier, everywhere | Most % of the award's own spend this supplier may win. Spend is landed cost plus one-off charges, before rebates. | max_spend_share |
| spend_cap | the supplier, everywhere | Most this supplier may be paid in all, before rebates. | max_spend |
| min_total_award | the supplier, everywhere | The supplier gets nothing or at least this much spend in all. | min_total_spend |
| group | the supplier, everywhere | A group the supplier belongs to, such as local, diverse or incumbent. | supplier_group |
| group_share_min | the group the supplier is in | Least % of the award's spend that goes to the supplier's group. |  |
| group_share_max | the group the supplier is in | Most % of the award's spend that goes to the supplier's group. |  |
| region | the supplier, everywhere | Region the supplier ships from. |  |
| fx_rate | the supplier's region | Price multiplier for the region, %. 105 adds 5%. |  |
| logistics_cost | the supplier's region | Freight and duty per unit from the region. | freight |
| route | the supplier, everywhere | Shipping corridor the supplier depends on. |  |
| route_capacity | the supplier's route | Most units the corridor can carry. |  |
| route_share_cap | the supplier's route | Most % of all volume allowed through the corridor. |  |
| bundle | the supplier's bundle | Names a package. This row's price holds only if the supplier wins every part they quote under this name: all of its demand, or at least the row's moq. Their other rows still stand on their own. | package, bundle_id, bundle_name |
| max_total_suppliers | everyone | Most suppliers in the whole award. | max_suppliers_total |
| min_otif | everyone | Suppliers below this on-time record are out, everywhere. |  |
| period | the row | Period number. Demand and capacity on the row then apply to that period. |  |

Landed unit cost is `unit_cost x fx_rate + logistics_cost + noncost_adj`. The total is landed cost plus one-off charges,
less rebates. A rebate applies to the supplier's whole bill, one-off charges included. Of several levels, the best one
reached counts, for the whole bill.

**Spend** in a rule or a rebate level is what the award table shows: landed cost plus one-off charges, before rebates. A
share of spend is a share of the final award's own spend, so the limit moves with the total.

**A bundle** is a set of rows from one supplier with the same name under `bundle`. Its prices hold only if the supplier
wins every part in it: all of the demand, or at least the row's `moq`. On each part a supplier wins either their own quote
or one bundle, never both. A row's `fixed_cost` counts for that bundle only. Rules on the supplier or the part, such as
capacity, apply to a bundle too. A supplier can have rows with a bundle and rows without, and the same bundle name from
two suppliers means two bundles.

A share minimum rounds up to a whole unit and a share maximum rounds down. An award step that does not divide the demand
allows either whole unit next to it.

## Python API

```python
from p2clpfd import Solver

with Solver("quotes.csv", time_limit=60) as s:   # or Solver(rows), or s.load_text(csv)
    award = s.solve()
```

| Method | Answers |
|---|---|
| `solve(max_cost=None, changes=None)` | The award: `tco`, `allocations`, `optimal`. None if no award is possible. |
| `why(supplier, part, share_pct=, qty=)` | `awarded`, the `winning_quote`, and the `extra_cost` of giving them more. |
| `targets(supplier=None, part=None, limit=25)` | The winning quote for every losing one. |
| `sensitivity(step=None)` | `negotiation_levers`: what each rule costs, largest first. |
| `compare_scenarios(list, keep_award=True)` | `results` and `deltas` against the first scenario, and what its award would cost in each. |
| `diagnose()` | When nothing is possible: each single change that would be `enough`, and the total it leads to. |
| `exceptions(rules=None, counts=None, per="award")` | When a rule can't hold everywhere: the cheapest award for each number of exceptions to it. An exception is one supplier on one part, or with `per="part"` a part with any. |
| `correct(changes)` | Fixes the data or adds rules, in the form below, before anything is asked. |
| `validate()`, `rules()` | Problems in the data, and the rules as they were read. |
| `advise()`, `assess()` | The verdict and findings, and everything they are based on. |
| `solve_multiperiod()` | A plan per period, with stock carried. |
| `correct(changes)` | Fix the loaded data for every later question. Reports list the changes. |
| `solve_trace()` | What each supplier could still win after each kind of rule. |
| `set_award_grid(5)` | Award in 5% steps. |

When `optimal` is False, `lower_bound` and `gap_pct` say how much could still be saved at most. `SolveTimeout` means
that time ran out before any award was found, which is not the same as impossible. Every error derives from
`P2CLPFDError`; bad data is a `DataError`, which is also a `ValueError`.

A `Solver` keeps one Prolog process. Calls from several threads take turns. For parallel work, use a solver each.

## What-ifs

A change names who it applies to and sets columns, exactly as a row would. Leave out the part to change every quote of a
supplier, or the supplier to change a rule of the part.

| As data | Typed | Meaning |
|---|---|---|
| `{"supplier": "TI", "unit_cost": "+10%"}` | `supplier=TI unit_cost=+10%` | Every TI price up 10% |
| `{"part": "ABC", "supplier": "TI", "capacity": 500}` | `part=ABC supplier=TI capacity=500` | Set a value |
| `{"supplier": "TI", "global_share_cap": null}` | `supplier=TI global_share_cap=none` | Lift a rule |
| `{"supplier": "TI", "exclude": true}` | `supplier=TI exclude` | Leave a supplier out |
| `{"supplier": "TI Inc", "rename": "TI"}` | `supplier='TI Inc' rename=TI` | Join two spellings of one supplier |
| `{"group": "local", "group_share_min": 30}` | `group=local group_share_min=30` | Set a rule on a group |
| `{"supplier": "TI", "bundle": "valves", "unit_cost": "-3%"}` | `supplier=TI bundle=valves unit_cost=-3%` | Change, or `exclude`, a bundle |
| `{"global_share_cap": 40}` | `global_share_cap=40` | Set a supplier's rule for all of them |
| `{"where": {"Description": "Shaft"}, "min_suppliers": 2}` | as JSON | Every part whose row says so in another column. `part` can be a list |
| `{"part": "ABC", "supplier": "New", "unit_cost": 4}` | `part=ABC supplier=New unit_cost=4` | Add a quote |

`+10%` on a column that is itself a percentage adds ten points. Separate typed changes with `;`. On the command line,
name a scenario by putting `name:` in front. A change that names an unknown supplier, part or column is an error.

## Checking an award later

A report, as HTML or `--json`, carries a record: the SHA-256 of the quote file, the sheet, the versions, the settings and
the award. `p2clpfd verify award.html quotes.csv` answers three questions, and exits with 1 if any answer is no.

| Check | How |
|---|---|
| Same file? | The checksum. |
| Every rule kept, total right? | `audit.py` applies the rules in plain Python that shares no code with the engine. |
| Nothing cheaper? | The engine solves again. `--no-solve` skips it, and then SWI-Prolog is not needed. |

A proven award has the same cost every time. One that stopped at the time limit can differ between computers, and the
report says which it is. `verify` checks the record, not the sentences around it: compare the quantities it prints with
the document you were given. It cannot tell who made a report. Sign the file if that matters.

## How it is built

```
cli.py  mcp.py  report.py         what people and agents see
audit.py                          a saved award, checked without the engine
safety.py                         what is refused: names, sizes, paths
judgment.py  text.py              from an award to advice, in words
solver.py                         the Python API
sheet.py  model.py  changes.py    files, columns, what-ifs  ->  exact facts
engine.py                         one swipl process, JSON lines over a pipe
pl/server.pl  pl/ops.pl           the questions: solve, why, targets, levers, diagnose, exceptions
pl/model.pl                       what each rule means; every award is checked again here
pl/alloc.pl                       the optimizer: integers in, integers out
pl/block.pl  pl/lp.pl  pl/mend.pl   one part; the linear program; from its answers to an award
pl/terms.pl                       a bound that sees rebates and supplier limits
```

Prolog runs as a separate process and not through a compiled bridge. Installing therefore compiles nothing, any
SWI-Prolog from 9.0 works, and a crash or a timeout in the engine cannot take Python with it.

The MCP server supports protocol versions 2024-11-05 to 2025-11-25, which open with `initialize`, and the stateless
2026-07-28.

## How the engine works

Money and percentages are exact fractions, scaled to integers. There is no rounding error in a total and no tolerance in
a rule.

**One part.** Each quote becomes one or more ranges with a price and a fixed charge, so minimum orders, price breaks and
tooling have the same form. Relaxing each to a straight line and filling demand from the cheapest gives a lower bound.
Branching happens only where that answer breaks a rule. The work depends on the number of quotes, not of units.

**Rules across parts that do not bind.** Every part is solved alone first. If the shared rules happen to hold, that is
the optimum, and they cost nothing.

**Rules across parts that bind.** Charging a price per unit against a full cap separates the parts again, and the total
is then a proven lower bound for any price. A small linear program over the answers seen so far finds the best prices
(column generation). A repair step turns the answers into a legal award, and branching closes what gap is left, with
interval reasoning at each node to rule out options early.

**Shares of spend.** These rules charge for each coin of spend instead of each unit, in the same way. A charge on the
total appears on both sides, since the limit moves with the award.

**Rebates and limits on the number of suppliers.** The search first assumes the best level still open for each supplier
and any number of them, which can only be too cheap and so is a valid bound. If the answer earns its terms, it is right.
If not, `terms.pl` counts every quote twice, once in its part and once in its supplier's whole award, and moves cost
between the two until they agree. That bound sees what a rebate level asks for. It rules out most levels at once, and the
search splits on the rest. Good awards come from moving one supplier at a time to another level.

**Bundles.** The parts that share bundles are solved together, branching on whether each bundle is taken.

**Questions about an award.** A winning quote is found by asking what discount makes the cheapest award that uses the
supplier break even, and then whether any award pays one cent below that discount. If one does, it needs less, and the
question is asked again. Limits on shares of spend move with the price, so there the search also closes in on the nearest
price at which the award keeps them. Every quote gets a quick look first and longer ones in turn, on up to four cores. When
time runs out, the answer is a price that wins and a higher one that was proven not to. Where rules or rebates look at
spend, a price above that can win again, because the supplier then bills enough to reach a level. That is not searched
for. A rule's cost comes from loosening it
and solving again. A fix comes from removing one rule, then searching for the least it has to move.

**Exceptions.** An exception is one supplier's award on one part that breaks a rule. The optimizer treats their number as
one more limit across parts and puts a price on each exception, as it does for a unit against a cap. The award for a
number of exceptions is therefore the cheapest there is, found without trying combinations. The fewest that allow an
award come from bisection. Exceptions can be made to lead times, certificates, on-time delivery, two suppliers per part,
the largest and smallest share of a part, capacity and minimum orders. Rules on a supplier's whole award always hold, and
so does a rule that asks for more than two suppliers on a part.

`solve` stops at a proven gap of one millionth of the total, or at the time limit. It says `optimal` only when the gap
is zero.

## Tests

```bash
python -m unittest discover -s tests -t .
python benchmarks/benchmark.py --random 200    # against HiGHS, needs scipy
```

`tests/test_optimality.py` solves random events by trying every award and checks the engine's answers, its winning
quotes, the savings it claims for each rule and its fixes. The brute-force checker shares no code with the engine.

`tests/test_audit.py` checks hundreds more awards with `audit.py`, and that a changed one is caught. `tests/test_safety.py`
feeds the readers damaged and hostile files, and the MCP server requests it must refuse.
