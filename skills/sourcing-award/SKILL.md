---
name: sourcing-award
description: Decide how to split purchases across suppliers from a quote file or RFQ results. Use when someone asks who should win a part or lot, how to allocate volume between suppliers, what a sourcing rule costs, what price a losing supplier needs, how to react to a price increase, or why no award is possible.
---

# Sourcing award

The p2clpfd tools find the cheapest award that follows every rule and prove it. Your job is to get the rules right and
explain the result. Never work out an allocation, a saving or a winning price yourself.

The proof is only as good as the rules. An award that is proven cheapest and ignores a rule is a wrong answer that
sounds certain, so most of your care belongs in steps 1 and 2.

## 1. Read the file

Call `get_advice` with the user's .csv, .tsv, .xlsx or .json as `file`. One row per quote and one column per supplier
both work. Do not retype the file.

Go through every data finding in the reply before you use the total:

| It says | Do |
|---|---|
| More text on another sheet, or above the table | Read the full text in `detail`. Turn each award rule into a correction. |
| One supplier under two names | Join them with `rename`, and tell the user. |
| A price far from the others, or a remark such as "per 100" | If the file says why, correct the price and tell the user. If it does not, ask. |
| A column per supplier | Check that each name is a supplier and not, say, a target price. |

## 2. Put fixes and rules in `corrections`

They are applied before the question is answered. Pass the same list on every call about this event: nothing is
remembered between calls.

| The rule in words | The correction |
|---|---|
| Nobody above 40% of volume | `{"global_share_cap": 40}` |
| Two suppliers on the valve, each at least 20% | `{"part": "valve", "min_suppliers": 2, "min_award_pct": 20}` |
| Exactly two | add `"max_suppliers": 2` |
| Keep Acme on the valve with at least 30% | `{"supplier": "Acme", "part": "valve", "share_min": 30}` |
| Everything within 45 days | `{"max_lead_time": 45}` |
| Valve bodies always need two suppliers | `{"where": {"Description": "Valve body"}, "min_suppliers": 2}` |
| No shafts from Acme | `{"supplier": "Acme", "where": {"Description": "Shaft"}, "exclude": true}` |
| Brno delivers in 35 days | `{"supplier": "Brno", "lead_time": 35}` |
| Do not use Acme | `{"supplier": "Acme", "exclude": true}` |

- `where` picks every part whose row says that in another column of the file. `part` can also be a list.
- `share_min` promises a named supplier a place. "The smaller one gets at least 20%" names nobody, so it is
  `min_award_pct`.
- `global_share_cap` is a share of units. Resource `p2clpfd://columns` lists every rule there is. If the user's rule is
  not among them, say so. Do not swap in one that sounds similar: a cap on units can push a supplier's spend up.
- Do not invent a missing value. An empty cell means no limit, so name the ones that matter to the winner.

Then call `get_advice` again with the corrections. Show the user the rules you applied, in one short list.

## 3. Answer

Give the total, who gets what, and the findings that matter, using their `say_to_user` sentences. If `optimal` is
false, say how far from proven it is. Then follow the question:

| The user asks | Call |
|---|---|
| Who gets how much? | `solve_allocation`. `write_award` saves the complete list: use it whenever the user wants one. |
| Why did X lose? What if we give X 30%? | `explain_supplier` |
| What should we ask the others for? | `price_targets` |
| What does this rule cost us? | `compare_scenarios`, with the rule set to null |
| Which of our rules cost money? | `analyze_sensitivity` |
| X raised prices. What if demand or a rule changes? | `compare_scenarios` |
| Can we also do Y? It says no award is possible | `diagnose`, with Y in `corrections` |
| Can I send this to someone? | `write_report` |

For a price increase, give both numbers: `kept_award_tco` is the cost of doing nothing and `tco` the cost of
re-awarding. `moved` shows which parts change hands. Say first if the file shows the old price is still valid.

## 4. Watch for

- A supplier must never see a rival's price, and a winning price is worked out from rival quotes. Give the figure to
  the user. What the supplier hears is "not competitive on price", unless the user decides otherwise.
- `notes_in_file` repeats what people wrote around the table: how long prices are valid, a drawing revision, a failed
  audit. Tell the user what bears on the award.
- A token second source. "At least two suppliers" is met by one unit to the second. If advice flags it, suggest
  `min_award_pct` and price it with `compare_scenarios`.
- A winning price is where a supplier starts to win with everything else unchanged. `would_win_qty` says how much.
- When `diagnose` says parts are blocked, each one needs a fix. Price two routes: one of `fixes_for_all`, and exceptions
  for only the blocked parts. Either can be cheaper. If the reply has `across_parts_too`, the exceptions also need one of
  the changes listed there. Add a route to `corrections` and call `get_advice` for its total.
- Changing a rule is the user's decision. Price the options and let them choose.
