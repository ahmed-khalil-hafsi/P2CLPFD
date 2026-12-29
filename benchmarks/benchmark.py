"""
How long P2CLPFD takes, and whether HiGHS agrees with it.

    python benchmarks/benchmark.py               time every case
    python benchmarks/benchmark.py --highs       also solve them with HiGHS (needs scipy)
    python benchmarks/benchmark.py --random 200  compare answers on 200 random events
    python benchmarks/benchmark.py --exceptions 50   the same for the cheapest exceptions to a rule
    python benchmarks/benchmark.py --write DIR   write the events as CSV files

Events are generated from fixed seeds, so everyone measures the same thing.
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from p2clpfd import Solver, SolveTimeout  # noqa: E402

#: name -> (parts, suppliers, rules). A rule with a fraction applies to that
#: share of the rows, parts or suppliers; cap is a percentage of all volume,
#: spend_share and group_min of all spend; max_total and bundles are counts.
CASES = {
    "10 parts, no shared rules": (10, 5, {}),
    "1,000 parts, no shared rules": (1000, 5, {}),
    "1,000 parts, minimum orders, tooling, dual sourcing": (1000, 5, {"moq": 1, "fixed": 1, "dual": 1}),
    "5 parts, 30% cap per supplier": (5, 5, {"cap": 30}),
    "10 parts, 30% cap, dual sourcing": (10, 5, {"cap": 30, "dual": 1}),
    "20 parts, 30% cap, dual sourcing, minimum orders": (20, 5, {"cap": 30, "dual": 1, "moq": 1}),
    "200 parts, 25% cap, all of the above plus tooling": (200, 5, {"cap": 25, "dual": 1, "moq": 1, "fixed": 1}),
    "1,000 parts, 25% cap": (1000, 5, {"cap": 25}),
    "300 parts, 12 suppliers, 25% of spend each": (300, 12, {"spend_share": 25, "moq": 0.5, "fixed": 0.3}),
    "300 parts, 12 suppliers, rebates at two spend levels": (300, 12, {"rebates": 1, "moq": 0.5}),
    "300 parts, 12 suppliers, at most 5 of them": (300, 12, {"max_total": 5, "moq": 0.5}),
    "300 parts, 12 suppliers, bundles of ten parts": (300, 12, {"bundles": 4}),
    "300 parts, 12 suppliers, 30% to local suppliers, 25% of spend each, rebates, at most 8":
        (300, 12, {"spend_share": 25, "rebates": 0.5, "max_total": 8, "group_min": 30, "moq": 0.5, "fixed": 0.3}),
    "1,000 parts, 20 suppliers, 20% of spend each, dual sourcing, minimum orders":
        (1000, 20, {"spend_share": 20, "dual": 0.3, "moq": 0.5}),
}


def event(seed: int, parts: int, suppliers: int, rules: dict) -> list[dict]:
    """A random event with whole-number prices."""
    rng = random.Random(seed)
    names = [f"s{i}" for i in range(suppliers)]
    level = {s: rng.uniform(0.9, 1.1) for s in names}
    chance = lambda rule: rng.random() < rules.get(rule, 0)  # noqa: E731
    rows = []
    for p in range(parts):
        demand = rng.randint(*rules.get("demand", (100, 5000)))
        price = rng.randint(20, 500)
        dual = chance("dual")
        least_pct = rng.choice([7, 20, 33]) if chance("min_award") else 0
        for s in names:
            row = {"part": f"p{p}", "supplier": s, "demand": demand,
                   "unit_cost": max(1, round(price * level[s] * rng.uniform(0.85, 1.15)))}
            if dual:
                row["min_suppliers"] = 2
            if least_pct:
                row["min_award_pct"] = least_pct
            if rng.random() < 0.4:
                row["capacity"] = rng.randint(demand // 3, demand)
            if chance("moq"):
                row["moq"] = max(1, demand // rng.randint(5, 12))
            if chance("fixed"):
                row["fixed_cost"] = rng.randint(1, max(1, price * demand // 40))
            if chance("share_max"):
                row["share_max"] = rng.choice([30, 50, 60])
            elif chance("share_min"):
                row["share_min"] = rng.choice([5, 12, 20])
            if rules.get("cap"):
                row["global_share_cap"] = rules["cap"]
            rows.append(row)
    return shared_rules(rng, rows, names, rules)


def shared_rules(rng: random.Random, rows: list[dict], names: list[str], rules: dict) -> list[dict]:
    """Add the rules that look at a supplier's whole award, and prices for parts together."""
    typical = sum(r["unit_cost"] * r["demand"] for r in rows) // len(names) ** 2
    every: dict[str, dict] = {s: {} for s in names}
    for i, s in enumerate(names):
        if rules.get("spend_share"):
            every[s]["spend_share_cap"] = rules["spend_share"]
        if rng.random() < rules.get("spend_cap", 0):
            every[s]["spend_cap"] = round(typical * rng.uniform(1, 3))
        if rng.random() < rules.get("min_total", 0):
            every[s]["min_total_award"] = max(1, round(typical * rng.uniform(0.2, 1)))
        if rng.random() < rules.get("rebates", 0):
            low = max(1, round(typical * rng.uniform(0.5, 1.5)))
            every[s]["spend_rebates"] = f"{low}:{rng.choice([1, 2])}; {2 * low}:{rng.choice([3, 5])}"
        if rules.get("group_min"):
            every[s]["group"] = "local" if i % 3 == 0 else "other"
            if i % 3 == 0:
                every[s]["group_share_min"] = rules["group_min"]
    rows = [{**r, **every[r["supplier"]]} for r in rows]
    if rules.get("max_total"):
        rows[0]["max_total_suppliers"] = rules["max_total"]
    parts = list(dict.fromkeys(r["part"] for r in rows))
    quoted = {(r["supplier"], r["part"]): r for r in rows}
    for s in names:
        for b in range(rules.get("bundles", 0)):
            for part in rng.sample(parts, min(10, len(parts))):
                row = {k: v for k, v in quoted[s, part].items() if k not in ("capacity", "moq", "fixed_cost", "share_max")}
                row.update(bundle=f"b{b}", unit_cost=max(1, round(row["unit_cost"] * rng.uniform(0.85, 0.97))),
                           moq=max(1, row["demand"] // rng.choice([1, 2, 3])))
                rows.append(row)
    return rows


def with_lead_times(rows: list[dict], seed: int, most: int) -> list[dict]:
    """The same event, with a lead time on every quote and a limit on every part."""
    rng = random.Random(seed)
    days = {(r["supplier"], r["part"]): 5 * rng.randint(4, 16) for r in rows}
    return [{**r, "lead_time": days[r["supplier"], r["part"]], "max_lead_time": most} for r in rows]


def highs(rows: list[dict], limit: float, exceptions: int = 0, per: str = "award") -> tuple[str, float, float]:
    """(status, cost, seconds) from HiGHS, on a model written independently of the engine.

    Up to `exceptions` awards may be too slow, or the only one on a part that asks for two.
    With per="part", up to so many parts may have such awards."""
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix

    n = len(rows)  # variables: a quantity per row, an on/off switch per row, then the extras
    cost = [float(r["unit_cost"]) for r in rows] + [float(r.get("fixed_cost", 0)) for r in rows]
    upper, whole = [r["demand"] for r in rows] + [1] * n, [1] * (2 * n)
    entries, low, high = [], [], []

    def constrain(terms, at_least, at_most):
        entries.extend((len(low), column, value) for column, value in terms)
        low.append(at_least)
        high.append(at_most)

    def variable(price=0.0, most=1.0, integer=1):
        cost.append(price)
        upper.append(most)
        whole.append(integer)
        return len(cost) - 1

    by_part, by_supplier, by_pair, by_bundle = {}, {}, {}, {}
    for i, r in enumerate(rows):
        by_part.setdefault(r["part"], []).append(i)
        by_supplier.setdefault(r["supplier"], []).append(i)
        by_pair.setdefault((r["supplier"], r["part"]), []).append(i)
        if "bundle" in r:
            by_bundle.setdefault((r["supplier"], r["bundle"]), []).append(i)
    pair_rule = {}  # a rule on a supplier's quote also holds for what they win of the part in a bundle
    for r in rows:
        kept = pair_rule.setdefault((r["supplier"], r["part"]), {})
        kept.update({k: r[k] for k in ("capacity", "share_max", "share_min", "min_award_pct") if k in r})
    for i, r in enumerate(rows):
        d, rule = r["demand"], pair_rule[r["supplier"], r["part"]]
        most = min(d, rule.get("capacity", d), rule.get("share_max", 100) * d // 100)
        least = max(1, r.get("moq", d if "bundle" in r else 1), -(-rule.get("share_min", 0) * d // 100),
                    -(-rule.get("min_award_pct", 0) * d // 100))
        constrain([(i, 1), (n + i, -most)], -np.inf, 0)
        constrain([(i, 1), (n + i, -least)], 0, np.inf)
    for pair, members in by_pair.items():
        constrain([(n + i, 1) for i in members], 1 if pair_rule[pair].get("share_min") else 0, 1)
    for members in by_bundle.values():
        won = variable()
        for i in members:
            constrain([(n + i, 1), (won, -1)], 0, 0)
    exceptional: list[int] = []
    for members in by_part.values():
        first = rows[members[0]]
        constrain([(i, 1) for i in members], first["demand"], first["demand"])
        need, made = first.get("min_suppliers", 1), []
        if exceptions:
            for i in members:
                made.append(variable())
                if rows[i].get("lead_time", 0) > first.get("max_lead_time", 999):
                    constrain([(n + i, 1), (made[-1], -1)], -np.inf, 0)
        else:
            for i in members:
                if rows[i].get("lead_time", 0) > first.get("max_lead_time", 999):
                    upper[n + i] = 0
        if made and per == "part":
            exceptional.append(variable())
            for e in made:
                constrain([(e, 1), (exceptional[-1], -1)], -np.inf, 0)
        else:
            exceptional.extend(made)
        constrain([(n + i, 1) for i in members] + [(e, 1) for e in made if need == 2], need, 2 * len(members))
    if exceptional:
        constrain([(e, 1) for e in exceptional], 0, exceptions)
    volume = sum(rows[m[0]]["demand"] for m in by_part.values())
    spend = {s: [(i, cost[i]) for i in m] + [(n + i, cost[n + i]) for i in m if cost[n + i]] for s, m in by_supplier.items()}
    everything = [term for terms in spend.values() for term in terms]
    # Constraints on money are divided by this, so that every row is of a similar size.
    unit = sum(max(rows[i]["unit_cost"] for i in m) * rows[m[0]]["demand"] for m in by_part.values()) / 100
    # A share of spend is a row over every quote. One total that they share keeps the model small.
    total = variable(most=np.inf, integer=0)
    constrain([(c, v / unit) for c, v in everything] + [(total, -1)], 0, 0)

    def share(suppliers, least_pct, most_pct):
        terms = [(c, v / unit) for s in suppliers for c, v in spend[s]]
        if least_pct is not None:
            constrain(terms + [(total, -least_pct / 100)], 0, np.inf)
        if most_pct is not None:
            constrain(terms + [(total, -most_pct / 100)], -np.inf, 0)

    used, groups = {}, {}
    for s, members in by_supplier.items():
        first = rows[members[0]]
        cap = first.get("global_share_cap", 100)
        constrain([(i, 1) for i in members], 0, cap * volume // 100)
        share([s], None, first.get("spend_share_cap"))
        if "spend_cap" in first:
            constrain([(c, v / unit) for c, v in spend[s]], 0, first["spend_cap"] / unit)
        used[s] = variable()
        for i in members:
            constrain([(n + i, 1), (used[s], -1)], -np.inf, 0)
        if "min_total_award" in first:
            constrain([(c, v / unit) for c, v in spend[s]] + [(used[s], -first["min_total_award"] / unit)], 0, np.inf)
        levels = []
        for level in filter(None, first.get("spend_rebates", "").split(";")):
            start, pct = map(int, level.split(":"))
            levels.append(variable())
            saved = variable(-unit, np.inf, 0)
            constrain([(c, v / unit) for c, v in spend[s]] + [(levels[-1], -start / unit)], 0, np.inf)
            constrain([(saved, 1)] + [(c, -v * pct / 100 / unit) for c, v in spend[s]], -np.inf, 0)
            constrain([(saved, 1), (levels[-1], -pct)], -np.inf, 0)  # unit is 1% of the most anyone could bill
        if levels:
            constrain([(level, 1) for level in levels], 0, 1)
        if "group" in first:
            groups.setdefault(first["group"], []).append(s)
    for members in groups.values():
        first = rows[by_supplier[members[0]][0]]
        share(members, first.get("group_share_min"), first.get("group_share_max"))
    most = next((r["max_total_suppliers"] for r in rows if "max_total_suppliers" in r), len(used))
    constrain([(z, 1) for z in used.values()], 0, most)

    at, column, value = zip(*entries)
    matrix = coo_matrix((value, (at, column)), shape=(len(low), len(cost))).tocsr()
    start = time.perf_counter()
    result = milp(np.array(cost, float), constraints=LinearConstraint(matrix, low, high), bounds=Bounds(0, upper),
                  integrality=np.array(whole), options={"mip_rel_gap": 0, "time_limit": limit})
    status = {0: "optimal", 1: "time limit", 2: "infeasible"}.get(result.status, "failed")
    return status, result.fun, time.perf_counter() - start


def ours(solver: Solver, rows: list[dict], limit: float) -> tuple[str, float, float]:
    """(status, cost, seconds), loading included."""
    start = time.perf_counter()
    try:
        solver.load_rows(rows)
        award = solver.solve(time_limit=limit)
    except SolveTimeout:
        return "time limit", float("nan"), time.perf_counter() - start
    took = time.perf_counter() - start
    if award is None:
        return "infeasible", float("nan"), took
    return ("optimal" if award["optimal"] else f"within {award['gap_pct']:.1g}%"), award["tco"], took


def show(name: str, answer: tuple[str, float, float]) -> str:
    status, cost, seconds = answer
    return f"{name} {seconds:7.2f}s {status}" + (f" {cost:,.0f}" if cost == cost and cost is not None else "")


def random_rules(rng: random.Random) -> dict:
    return {k: rng.choice(v) for k, v in {
        "cap": [0, 0, 25, 30, 40, 55], "moq": [0, 0.5, 1], "fixed": [0, 0.5, 1], "dual": [0, 0.5, 1],
        "share_max": [0, 0.3], "share_min": [0, 0.1], "min_award": [0, 0.4],
        "spend_share": [0, 0, 0, 30, 45, 60], "spend_cap": [0, 0, 0.5], "min_total": [0, 0, 0.5], "rebates": [0, 0, 1],
        "group_min": [0, 0, 0, 25, 60], "max_total": [0, 0, 2, 3], "bundles": [0, 0, 1, 2], "demand": [(3, 12), (20, 400), (1000, 90000)]}.items()}


def compare_exceptions(solver: Solver, count: int) -> int:
    """Is each award the cheapest for its number of exceptions, and is the fewest really the fewest?"""
    wrong = unproven = checked = 0
    for seed in range(count):
        rng = random.Random(seed)
        rules = {**random_rules(rng), "share_min": 0}
        rows = with_lead_times(event(seed, rng.randint(2, 8), rng.randint(2, 6), rules), seed, rng.choice([30, 45, 60]))
        solver.load_rows(rows)
        per = rng.choice(["award", "part"])
        answer = solver.exceptions(["max_lead_time", "min_suppliers"], per=per, time_limit=20)
        if not answer["complete"]:
            unproven += 1
            continue
        # (exceptions allowed, the cost there should be), None where no award should exist
        claims = [(o["exceptions"], o["tco"], o["optimal"]) for o in answer["options"]]
        if answer["status"] == "infeasible":
            claims.append((len(rows), None, True))
        elif answer["fewest"]:
            claims.append((answer["fewest"] - 1, None, True))
        for allowed, cost, proven in claims:
            status, best, _ = highs(rows, 15, allowed, per)
            checked += 1
            if status not in ("optimal", "infeasible") or not proven:
                unproven += 1
            elif (status == "optimal") != (cost is not None) or (cost and abs(best - cost) > max(0.01, 1e-7 * cost)):
                wrong += 1
                print("DISAGREE", seed, per, allowed, cost, status, best)
    print(f"{count} random events, {checked} claims about exceptions: {wrong} disagreements, {unproven} not proven by both")
    return wrong


def compare_targets(solver: Solver, count: int) -> int:
    """Does each losing quote win just below its winning price, and not just above it?

    With a rebate on spend, or another rule on spend, a price that loses can win again when it is raised:
    the supplier then bills enough. So a win a step above counts as wrong only if there is no loss before it."""
    wrong = unproven = checked = again = 0
    for seed in range(count):
        rng = random.Random(seed)
        rules = {**random_rules(rng), "demand": rng.choice([(3, 12), (20, 400)])}
        rows = event(seed, rng.randint(2, 8), rng.randint(2, 6), rules)
        solver.load_rows(rows)
        try:
            today = solver.solve(time_limit=20)
        except SolveTimeout:
            continue
        if today is None or not today["optimal"]:
            continue
        won = {(s["supplier"], a["part"]) for a in today["allocations"] for s in a["suppliers"]}
        report = solver.targets(limit=1000, time_limit=20)
        unproven += report["not_priced"]
        priced = {(t["supplier"], t["part"]): t for t in report["targets"]}
        close = max(0.01, 1e-7 * today["tco"])  # what HiGHS can tell apart
        for row in rows:
            who = row["supplier"], row["part"]
            if "bundle" in row or who in won or report["not_priced"]:
                continue
            target = priced.get(who)
            step = max(0.02, 0.001 * row["unit_cost"])
            # (price, whether the award should then be cheaper than today's)
            claims = [(0, False)] if target is None else [
                (max(0, target["winning_quote"] - step), True),
                (target.get("winning_quote_below", target["winning_quote"]) + step, False)]
            for price, cheaper in claims:
                status, best, _ = highs([{**r, "unit_cost": price} if r is row else r for r in rows], 15)
                checked += 1
                if status != "optimal":
                    unproven += 1
                elif cheaper != (best < today["tco"] - close):
                    if target and not cheaper and highs(
                            [{**r, "unit_cost": price - step + 0.0101} if r is row else r for r in rows],
                            15)[1] >= today["tco"] - close:
                        again += 1
                    elif cheaper and best <= today["tco"] + close and step * row.get("moq", 1) < 2 * close:
                        unproven += 1  # they win too little there to see it
                    else:
                        wrong += 1
                        print("DISAGREE", seed, who, price, cheaper, today["tco"], best)
    print(f"{count} random events, {checked} claims about winning prices: "
          f"{wrong} disagreements, {again} that win again higher up, {unproven} not proven by both")
    return wrong


def compare_random(solver: Solver, count: int) -> int:
    wrong = unproven = feasible = 0
    for seed in range(count):
        rng = random.Random(seed)
        rules = random_rules(rng)
        rows = event(seed, rng.randint(1, 8), rng.randint(2, 6), rules)
        a, b = ours(solver, rows, 10), highs(rows, 15)
        feasible += b[0] == "optimal"
        if a[0] not in ("optimal", "infeasible") or b[0] not in ("optimal", "infeasible"):
            unproven += 1
        elif a[0] != b[0] or (a[0] == "optimal" and abs(a[1] - b[1]) > max(0.01, 1e-7 * a[1])):
            wrong += 1
            print("DISAGREE", seed, a, b)
    print(f"{count} random events, {feasible} with an award: {wrong} disagreements, {unproven} not proven by both in time")
    return wrong


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--highs", action="store_true")
    parser.add_argument("--random", type=int, metavar="N")
    parser.add_argument("--exceptions", type=int, metavar="N")
    parser.add_argument("--targets", type=int, metavar="N")
    parser.add_argument("--write", metavar="DIR")
    parser.add_argument("--time-limit", type=float, default=20)
    args = parser.parse_args()
    with Solver() as solver:
        solver.load_rows(event(0, 1, 2, {}))
        solver.solve()  # start the engine, so no case pays for it
        if args.exceptions:
            return 1 if compare_exceptions(solver, args.exceptions) else 0
        if args.targets:
            return 1 if compare_targets(solver, args.targets) else 0
        if args.random:
            return 1 if compare_random(solver, args.random) else 0
        for i, (name, (parts, suppliers, rules)) in enumerate(CASES.items()):
            rows = event(7, parts, suppliers, rules)
            if args.write:
                os.makedirs(args.write, exist_ok=True)
                with open(os.path.join(args.write, f"case{i + 1}.csv"), "w", newline="") as fh:
                    columns = list(dict.fromkeys(k for r in rows for k in r))
                    writer = csv.DictWriter(fh, columns)
                    writer.writeheader()
                    writer.writerows(rows)
                continue
            print(name)
            print(show("  P2CLPFD", ours(solver, rows, args.time_limit)))
            if args.highs:
                print(show("  HiGHS  ", highs(rows, args.time_limit)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
