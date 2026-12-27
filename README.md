# P2CLPFD

**Who gets the volume?** P2CLPFD finds the cheapest way to split purchases across suppliers under your sourcing rules,
and proves that no cheaper one exists. Then it tells you what to do about it: which rule costs money, what each losing
supplier would have to quote, and what to change when the rules contradict each other.

Use it from the command line, from Python, or hand it to an agent such as Claude. The engine is Prolog. There are no
Python dependencies.

```
$ p2clpfd examples/sample.csv

Award: total cost 19,534
========================

part1
  supplier   qty  unit  subtotal
  ---------  ---  ----  --------
  supplier2   75    13       975
  supplier3  175    45     7,875

part2
  supplier   qty  unit  subtotal
  ---------  ---  ----  --------
  supplier2  113    33     3,729
  supplier3  107    65     6,955

Proven: no cheaper award satisfies the rules. (0.01s)

What to look at
===============
 ! Spend is concentrated: supplier3 would hold 75.9% of it (14,830), which is a lot of leverage to give one supplier.
 + Moving the share cap on supplier2 to 45% would save 736 (3.8% of the total).
```

## Install

You need SWI-Prolog 9 or later and Python 3.9 or later.

```bash
brew install swi-prolog          # or: sudo apt install swi-prolog
pip install p2clpfd
p2clpfd doctor                   # checks that everything works
```

More ways to install, and what to do when it fails: [INSTALL.md](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/INSTALL.md).

## Ask it things

Start with `p2clpfd sample`, which writes an example `quotes.csv`.

| Question | Command |
|---|---|
| What should I award, and what should I worry about? | `p2clpfd quotes.csv` |
| Just the award, also as a file | `p2clpfd solve quotes.csv -o award.csv` |
| Why did supplier1 lose part1, and what would 20% for them cost? | `p2clpfd why quotes.csv supplier1 part1 --share 20` |
| What would each loser have to quote? | `p2clpfd targets quotes.csv` |
| Which of our rules cost money? | `p2clpfd sensitivity quotes.csv` |
| What if supplier2 raises prices 10%? | `p2clpfd whatif quotes.csv "supplier=supplier2 unit_cost=+10%"` |
| Why is no award possible, and what does each way out cost? | `p2clpfd diagnose quotes.csv` |
| We can't have a 40-day lead time everywhere. Where do exceptions cost least? | `p2clpfd exceptions quotes.csv --fix max_lead_time=40` |
| Is my data sound? | `p2clpfd validate quotes.csv` |
| What rules did it read? | `p2clpfd rules quotes.csv` |
| How did the rules narrow it down? | `p2clpfd trace quotes.csv` |
| When should I buy? ([needs a `period` column](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/examples/sample_multiperiod.csv)) | `p2clpfd plan forecast.csv` |
| Something I can file or send to a colleague | `p2clpfd report quotes.csv -o award.html` |
| Does a saved award still hold? | `p2clpfd verify award.html quotes.csv` |

Every command takes `--fix`, which corrects the data or adds a rule without editing the file:
`--fix "supplier='TI Inc' rename=TI" --fix "global_share_cap=40"`. Every command takes `--json`. A file named `-` is read from stdin. Exit codes: 0 answered, 1 no award is possible or
the data has an error, 2 bad input, 3 out of time.

## Give it to an agent

**Claude Code**, as a plugin with the tools and a skill that knows how to use them:

```
/plugin install p2clpfd --marketplace ahmed-khalil-hafsi/P2CLPFD
```

**Any MCP client**, after installing the package:

```json
{ "mcpServers": { "p2clpfd": { "command": "p2clpfd", "args": ["mcp"] } } }
```

Then ask in your own words: *"Here are the quotes. Keep two sources on the valve and nobody above 40%. Who wins, and
what do I say to the others?"* The agent passes the file, plus a short list of `corrections`: the rules you told it, and any
name or price that needs fixing. Every answer repeats what is doubtful about the data until it is settled, such as award
rules on a second sheet, one supplier spelled two ways, or a price per 100 among prices per unit.

## The file

One row per supplier and part, as .csv, .tsv, .xlsx or .json. A sheet with a column per supplier works too. Four columns are required, and the rest are rules you
add when you need them. An empty cell means no limit.

```csv
part,supplier,demand,unit_cost,capacity,moq,dual_source
valve,acme,250,13.50,150,75,yes
valve,borex,250,14.20,,,
```

| Rule | Columns |
|---|---|
| Limits on one quote | `capacity`, `moq`, `share_min`, `share_max` |
| Price | `unit_cost`, `price_breaks` such as `1:4.20; 1000:3.90`, or a row per break with `tier_from` |
| One-off cost if awarded | `fixed_cost` |
| Number of suppliers on a part, and the least each gets | `min_suppliers`, `max_suppliers`, `dual_source`, `min_award_pct` |
| Limits across all parts, in units | `global_capacity`, `global_share_cap` |
| Limits across all parts, in money | `spend_share_cap`, `spend_cap`, `min_total_award` |
| Number of suppliers in the whole award | `max_total_suppliers` |
| Spend for a group, such as local or new suppliers | `group`, `group_share_min`, `group_share_max` |
| Rebates on all spend, with one or more levels | `volume_rebates` such as `10000:2; 50000:5`, `spend_rebates`, or `rebate_threshold` with `rebate_pct` |
| Prices that hold only for several parts together | `bundle` |
| Landed cost | `region`, `fx_rate`, `logistics_cost`, `noncost_adj` |
| Shipping routes | `route`, `route_capacity`, `route_share_cap` |
| Who may compete | `otif`, `min_otif`, `lead_time`, `max_lead_time`, `certifications`, `required_certs` |
| Round splits, such as 60/40 | `share_increment` |
| Several periods | `period`, `holding_cost` |

Prices can have decimals. Quantities are whole units. Shares are shares of units, unless the column says spend. Spend is landed cost plus one-off charges, before
rebates. Common other headings
(`vendor`, `price`, `min_order`) are understood, and the [full list](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/TECHNICAL.md#columns) says which. A cell that
cannot be read, a contradiction between rows or half a rule is an error that names the line. A heading it does not know
is reported by `validate`. Title rows above the table, totals below it, units in headings such as `Price (EUR)` and
prices marked "no bid" are understood. A file that mixes currencies is refused.

## Python

```python
from p2clpfd import Solver

s = Solver("quotes.csv")          # or a list of dicts
award = s.solve()
award["tco"], award["optimal"]    # 19534, True

s.why("supplier1", "part1", share_pct=20)["extra_cost"]
s.solve(changes={"supplier": "supplier2", "unit_cost": "+10%"})["tco"]
s.advise()["verdict"]
```

## How fast, and is it right?

Loading and solving, on one core of a cloud machine. The version before 1.0 was stopped after 60 seconds.

| Event | Before 1.0 | Now |
|---|---|---|
| 10 parts, no shared rules | 0.04 s | 0.01 s |
| 1,000 parts, no shared rules | over 60 s, or 2.9 s in 5% steps | 0.35 s |
| 5 parts, 30% cap per supplier | over 60 s, or 0.3 s in 5% steps | 0.02 s |
| 10 parts, 30% cap, dual sourcing | over 60 s | 0.01 s |
| 20 parts, 30% cap, dual sourcing, minimum orders | over 60 s | 0.04 s |
| 1,000 parts, 25% cap | over 60 s | 0.64 s |
| 200 parts, 25% cap, dual sourcing, minimum orders, tooling | over 60 s | 0.5 s |

Those events have 5 suppliers. The rules on money and bundles are new, and these events are larger:

| Event | Time |
|---|---|
| 300 parts, 12 suppliers, 25% of spend each, minimum orders, tooling | 0.4 s |
| 300 parts, 12 suppliers, bundles of ten parts | 0.3 s |
| 300 parts, 12 suppliers, at most 5 of them, minimum orders | 2.7 s, to within 0.0001% |
| 300 parts, 12 suppliers, two rebate levels each, minimum orders | 60 s, to within 0.002% |
| 1,000 parts, 20 suppliers, 20% of spend each, dual sourcing, minimum orders | 2.2 s |

The number of units does not matter: a million take as long as ten.

**Right** is checked three ways. The tests solve hundreds of random small events by trying every possible award and
compare. [`benchmarks/benchmark.py`](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/benchmarks/benchmark.py) compares larger ones with HiGHS, an established
optimizer. And every award is checked against your rules again before you see it.

**Where it stops.** Hundreds of parts where many suppliers offer rebates in levels can take longer than the time limit
(60 seconds, `--time-limit`) to prove. You then get the best award found and the most that could still be saved, and it is
never called optimal. Limits on spend that leave almost no room, such as 30% at least and 30% at most, can run out of
time without an answer. Discounts that depend on winning a different part, other than through a bundle, are not supported.

## In a company

- **Nothing leaves the machine.** No network calls, no telemetry, no account, no Python dependencies.
- **Quote files are not trusted.** Oversized, malformed and disguised input is refused with a reason.
- **An award can be checked later.** A report carries the checksum of its quote file, and `p2clpfd verify` applies every
  rule again in separate code, adds the total up and solves once more.
- **An agent can be fenced in.** The MCP server reads quote files, writes reports and award lists, and does nothing
  else.
- **The license is GPL v3.** Using and changing it inside your company carries no duty to publish. Distributing it does.

Prices given to an agent do reach that agent's model provider. [SECURITY.md](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/SECURITY.md) has the details,
the limits, and what has not been done, such as an outside audit.

## When to use something else

- **You need suppliers to log in and bid**, or an auction. That is a sourcing suite, such as
  Keelvar, Coupa or Jaggaer. P2CLPFD starts when the quotes are in.
- **Your problem is not an award**, but routing or scheduling. Use a general solver such as OR-Tools or HiGHS.
- **You have two suppliers and one price rule.** A spreadsheet is fine.

P2CLPFD is for the step in between: quotes in a file, rules that interact, and a decision you have to defend.

## More

- [TECHNICAL.md](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/TECHNICAL.md): columns, Python API, what-if syntax, how the engine works
- [ROADMAP.md](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/ROADMAP.md): what is next
- [P2Predict](https://github.com/ahmed-khalil-hafsi/P2Predict): what a part should cost, before you decide who gets it

Built by [Ahmed K. Hafsi](https://ahmedhafsi.com), who works on negotiation and applied game theory in industrial
procurement.

Copyright (c) 2023-2026 Ahmed Khalil Hafsi. Licensed under the [GNU GPL v3](https://github.com/ahmed-khalil-hafsi/P2CLPFD/blob/main/LICENSE).
