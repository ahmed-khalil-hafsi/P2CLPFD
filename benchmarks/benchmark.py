"""
How long P2CLPFD takes, and whether HiGHS agrees with it.

    python benchmarks/benchmark.py               time every case
    python benchmarks/benchmark.py --highs       also solve them with HiGHS (needs scipy)
    python benchmarks/benchmark.py --random 200  compare answers on 200 random events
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
#: share of the rows; cap and route_cap are percentages of all volume.
CASES = {
    "10 parts, no shared rules": (10, 5, {}),
    "1,000 parts, no shared rules": (1000, 5, {}),
    "1,000 parts, minimum orders, tooling, dual sourcing": (1000, 5, {"moq": 1, "fixed": 1, "dual": 1}),
    "5 parts, 30% cap per supplier": (5, 5, {"cap": 30}),
    "10 parts, 30% cap, dual sourcing": (10, 5, {"cap": 30, "dual": 1}),
    "20 parts, 30% cap, dual sourcing, minimum orders": (20, 5, {"cap": 30, "dual": 1, "moq": 1}),
    "200 parts, 25% cap, all of the above plus tooling": (200, 5, {"cap": 25, "dual": 1, "moq": 1, "fixed": 1}),
    "1,000 parts, 25% cap": (1000, 5, {"cap": 25}),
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
    return rows


def highs(rows: list[dict], limit: float) -> tuple[str, float, float]:
    """(status, cost, seconds) from HiGHS, on a model written independently of the engine."""
    import numpy as np
    from scipy.optimize import Bounds, LinearConstraint, milp
    from scipy.sparse import coo_matrix

    n = len(rows)  # variables: a quantity per row, then an on/off switch per row
    cost = [r["unit_cost"] for r in rows] + [r.get("fixed_cost", 0) for r in rows]
    entries, low, high = [], [], []

    def constrain(terms, at_least, at_most):
        entries.extend((len(low), column, value) for column, value in terms)
        low.append(at_least)
        high.append(at_most)

    by_part, by_supplier = {}, {}
    for i, r in enumerate(rows):
        by_part.setdefault(r["part"], []).append(i)
        by_supplier.setdefault(r["supplier"], []).append(i)
        d = r["demand"]
        most = min(d, r.get("capacity", d), r.get("share_max", 100) * d // 100)
        least = max(1, r.get("moq", 1), -(-r.get("share_min", 0) * d // 100),
                    -(-r.get("min_award_pct", 0) * d // 100))
        constrain([(i, 1), (n + i, -most)], -np.inf, 0)
        constrain([(i, 1), (n + i, -least)], 0, np.inf)
        if r.get("share_min"):
            constrain([(n + i, 1)], 1, 1)
    for members in by_part.values():
        first = rows[members[0]]
        constrain([(i, 1) for i in members], first["demand"], first["demand"])
        constrain([(n + i, 1) for i in members], first.get("min_suppliers", 1), len(members))
    volume = sum(rows[m[0]]["demand"] for m in by_part.values())
    for members in by_supplier.values():
        cap = rows[members[0]].get("global_share_cap", 100)
        constrain([(i, 1) for i in members], 0, cap * volume // 100)

    at, column, value = zip(*entries)
    matrix = coo_matrix((value, (at, column)), shape=(len(low), 2 * n)).tocsr()
    upper = [r["demand"] for r in rows] + [1] * n
    start = time.perf_counter()
    result = milp(np.array(cost, float), constraints=LinearConstraint(matrix, low, high), bounds=Bounds(0, upper),
                  integrality=np.ones(2 * n), options={"mip_rel_gap": 0, "time_limit": limit})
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


def compare_random(solver: Solver, count: int) -> int:
    wrong = unproven = feasible = 0
    for seed in range(count):
        rng = random.Random(seed)
        rules = {k: rng.choice(v) for k, v in {
            "cap": [0, 0, 25, 30, 40, 55], "moq": [0, 0.5, 1], "fixed": [0, 0.5, 1], "dual": [0, 0.5, 1],
            "share_max": [0, 0.3], "share_min": [0, 0.1], "min_award": [0, 0.4], "demand": [(3, 12), (20, 400), (1000, 90000)]}.items()}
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
    parser.add_argument("--write", metavar="DIR")
    parser.add_argument("--time-limit", type=float, default=20)
    args = parser.parse_args()
    with Solver() as solver:
        solver.load_rows(event(0, 1, 2, {}))
        solver.solve()  # start the engine, so no case pays for it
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
