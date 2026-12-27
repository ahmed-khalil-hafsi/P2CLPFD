---
name: sourcing-award
description: Decide how to split purchases across suppliers from a quote file or RFQ results. Use when someone asks who should win a part or lot, how to allocate volume between suppliers, what a sourcing rule costs, what price a losing supplier needs, or why no award is possible.
---

# Sourcing award

The p2clpfd tools find the cheapest award that follows every rule and prove it. Your job is to get the rules right and
explain the result. Never work out an allocation, a saving or a winning price yourself.

## 1. Get the data in

Pass a .csv, .tsv, .xlsx or .json file as `file`. One row is one supplier's quote on one part. If the user's file uses
other headings or a wide layout (one column per supplier), read resource `p2clpfd://columns`, reshape it, and pass
`rows`. Do not invent a missing value: an empty cell means no limit.

Rules said in conversation belong in the data too. "At least two suppliers on the valve" is `min_suppliers: 2` on
that part's rows. "Nobody above 40%" is `global_share_cap: 40` on every supplier, and it is a share of units, not of
spend. If the user means spend, say that this tool caps volume.

## 2. Check before you trust

If you built or reshaped the data, call `read_rules` and show the user the rules in a short list. A wrong rule gives a
confident wrong answer.

## 3. Answer

Call `get_advice` first. Give the total, who gets what, and the findings that matter, using their `say_to_user`
sentences. If `optimal` is false, say how far from proven it is.

Then follow the question:

| The user asks | Call |
|---|---|
| Who gets how much? | `solve_allocation` |
| Why did X lose? What if we give X 30%? | `explain_supplier` |
| What should we ask the others for? | `price_targets` |
| Which of our rules cost money? | `analyze_sensitivity` |
| What if prices, demand or a rule change? | `compare_scenarios` |
| It says no award is possible | `diagnose` |
| Can I send this to someone? | `write_report` |

## 4. Watch for

- A token second source. "At least two suppliers" is met by one unit to the second. If advice flags it, suggest a
  `share_min` and price it with `compare_scenarios`.
- A winning price is where a supplier starts to win, with everything else unchanged. It is not the price that wins the
  whole part.
- Changing a rule is the user's decision. Price the options and let them choose.
