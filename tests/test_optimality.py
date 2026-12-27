"""
Is the answer right? Every case here is also solved by trying every award.

The checker below knows the rules but shares no code with the engine, so the
two agreeing on hundreds of random events is evidence about both.
"""

import itertools
import random
import unittest
from fractions import Fraction
from math import ceil, floor

from p2clpfd import Solver

CASES = 400

#: Rule names in answers -> the column that sets them.
COLUMN = {
    "capacity": "capacity", "moq": "moq", "share_max": "share_max", "share_min": "share_min",
    "min_suppliers": "min_suppliers", "max_suppliers": "max_suppliers",
    "global_capacity": "global_capacity", "max_global_share": "global_share_cap",
    "min_award": "min_award_pct", "max_lead_time": "max_lead_time",
}


def random_event(rng: random.Random) -> list[dict]:
    """A small event with a random mix of rules."""
    suppliers = ["A", "B", "C"][: rng.randint(2, 3)]
    everywhere = {}
    for s in suppliers:
        extra = {}
        if rng.random() < 0.25:
            extra["global_capacity"] = rng.randint(2, 10)
        if rng.random() < 0.25:
            extra["global_share_cap"] = rng.choice([30, 40, 55, 70])
        if rng.random() < 0.25:
            extra.update(rebate_threshold=rng.randint(2, 9), rebate_pct=rng.choice([5, 10, 20]))
        if rng.random() < 0.2:
            extra["noncost_adj"] = rng.choice([-1, 0.5, 2])
        everywhere[s] = extra
    rows = []
    for part in ["p", "q"][: rng.randint(1, 2)]:
        demand = rng.randint(3, 7)
        rule = {}
        if rng.random() < 0.3:
            rule["min_suppliers"] = 2
        if rng.random() < 0.15:
            rule["max_suppliers"] = rng.randint(1, 2)
        if rng.random() < 0.2:
            rule["min_award_pct"] = rng.choice([15, 30, 45])
        for s in suppliers:
            row = {"part": part, "supplier": s, "demand": demand, "unit_cost": rng.randint(20, 60) / 4,
                   **rule, **everywhere[s]}
            if rng.random() < 0.4:
                row["capacity"] = rng.randint(1, 7)
            if rng.random() < 0.3:
                row["moq"] = rng.randint(2, 4)
            if rng.random() < 0.3:
                row["fixed_cost"] = rng.randint(1, 25)
            if rng.random() < 0.2:
                row["share_max"] = rng.choice([40, 60, 75])
            if rng.random() < 0.1:
                row["share_min"] = rng.choice([10, 25])
            if rng.random() < 0.25:
                base = row.pop("unit_cost")
                row["price_breaks"] = f"1:{base}; 4:{base - 1.5}"
            rows.append(row)
    return rows


def cost_of(row: dict, qty: int) -> Fraction:
    """What one award costs, one-off charge included."""
    if qty == 0:
        return Fraction(0)
    if "price_breaks" in row:
        breaks = [b.split(":") for b in row["price_breaks"].split(";")]
        price = [Fraction(p.strip()) for at, p in breaks if int(at) <= qty][-1]
    else:
        price = Fraction(str(row["unit_cost"]))
    return (price + Fraction(str(row.get("noncost_adj", 0)))) * qty + row.get("fixed_cost", 0)


def legal(row: dict, qty: int) -> bool:
    demand = row["demand"]
    if qty * 100 < row.get("share_min", 0) * demand:
        return False
    if qty == 0:
        return True
    return (
        qty >= row.get("moq", 1)
        and qty * 100 >= row.get("min_award_pct", 0) * demand
        and qty <= row.get("capacity", demand)
        and qty * 100 <= row.get("share_max", 100) * demand
    )


def on_grid(qty: int, demand: int, step: int) -> bool:
    """Is this a whole unit next to a multiple of step % of demand?"""
    levels = [Fraction(k * demand, 100) for k in range(0, 101, step)]
    return any(qty in (floor(level), ceil(level)) for level in levels)


def legal_splits(rows: list[dict], step: int = 0) -> list[tuple[int, ...]]:
    """Every way to source one part under its own rules."""
    demand = rows[0]["demand"]
    out = []
    for split in itertools.product(range(demand + 1), repeat=len(rows)):
        used = sum(1 for q in split if q)
        if (
            sum(split) == demand
            and rows[0].get("min_suppliers", 1) <= used <= rows[0].get("max_suppliers", len(rows))
            and all(legal(r, q) for r, q in zip(rows, split))
            and (not step or all(on_grid(q, demand, step) for q in split))
        ):
            out.append(split)
    return out


def total_cost(rows: list[dict], award: list[int]):
    """What an award costs, or None when it breaks a rule across parts."""
    volume = sum({r["part"]: r["demand"] for r in rows}.values())
    total = Fraction(0)
    for supplier in {r["supplier"] for r in rows}:
        mine = [(r, q) for r, q in zip(rows, award) if r["supplier"] == supplier]
        rule, units = mine[0][0], sum(q for _, q in mine)
        if units > rule.get("global_capacity", units) or units * 100 > rule.get("global_share_cap", 100) * volume:
            return None
        spend = sum(cost_of(r, q) for r, q in mine)
        if units >= rule.get("rebate_threshold", units + 1):
            spend *= Fraction(100 - rule["rebate_pct"], 100)
        total += spend
    return total


def brute_force(rows: list[dict], step: int = 0):
    parts = list(dict.fromkeys(r["part"] for r in rows))
    options = [legal_splits([r for r in rows if r["part"] == p], step) for p in parts]
    costs = (total_cost(rows, [q for split in combo for q in split]) for combo in itertools.product(*options))
    return min((c for c in costs if c is not None), default=None)


class TestAgainstBruteForce(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.solver = Solver()

    @classmethod
    def tearDownClass(cls):
        cls.solver.close()

    def test_every_answer_is_the_cheapest_legal_award(self):
        feasible = 0
        for seed in range(CASES):
            rows = random_event(random.Random(seed))
            with self.subTest(seed=seed, rows=rows):
                self.solver.load_rows(rows)
                best, answer = brute_force(rows), self.solver.solve()
                if best is None:
                    self.assertIsNone(answer)
                    continue
                feasible += 1
                self.assertIsNotNone(answer)
                self.assertTrue(answer["optimal"])
                self.assertAlmostEqual(answer["tco"], float(best), places=6)
                got = {(a["part"], s["supplier"]): s["qty"] for a in answer["allocations"] for s in a["suppliers"]}
                award = [got.get((r["part"], r["supplier"]), 0) for r in rows]
                self.assertEqual(total_cost(rows, award), best)
        # Guards the generator: a test of nothing but impossible events proves little.
        self.assertGreater(feasible, CASES // 2)
        self.assertLess(feasible, CASES)

    def test_round_steps_find_the_best_award_on_the_grid(self):
        solver = Solver()
        self.addCleanup(solver.close)
        solver.set_award_grid(25)
        for seed in range(CASES // 2):
            rows = random_event(random.Random(seed))
            with self.subTest(seed=seed, rows=rows):
                solver.load_rows(rows)
                best, answer = brute_force(rows, step=25), solver.solve()
                if best is None:
                    self.assertIsNone(answer)
                else:
                    self.assertAlmostEqual(answer["tco"], float(best), places=6)

    def test_a_priced_rule_saves_exactly_what_it_says(self):
        checked = 0
        for seed in range(CASES // 2):
            self.solver.load_rows(random_event(random.Random(seed)))
            for lever in self.solver.sensitivity(1).get("negotiation_levers", []):
                who = {k: lever[k] for k in ("supplier", "part") if lever.get(k)}
                change = {**who, COLUMN[lever["constraint"]]: lever["relaxed_limit"]}
                with self.subTest(seed=seed, lever=lever):
                    self.assertAlmostEqual(self.solver.solve(changes=change)["tco"], lever["new_tco"], places=6)
                    checked += 1
        self.assertGreater(checked, 50)

    def test_the_price_of_giving_a_supplier_more_is_exact(self):
        for seed in range(CASES // 4):
            rows = random_event(random.Random(seed))
            self.solver.load_rows(rows)
            for i, row in enumerate(rows):
                answer = self.solver.why(row["supplier"], row["part"], qty=2)
                if "extra_cost" not in answer:
                    continue
                parts = list(dict.fromkeys(r["part"] for r in rows))
                options = [legal_splits([r for r in rows if r["part"] == p]) for p in parts]
                awards = ([q for split in combo for q in split] for combo in itertools.product(*options))
                costs = [c for a in awards if a[i] >= 2 and (c := total_cost(rows, a)) is not None]
                with self.subTest(seed=seed, row=row):
                    self.assertAlmostEqual(answer["forced_tco"], float(min(costs)), places=6)

    def test_a_fix_from_diagnose_really_fixes_it(self):
        checked = 0
        for seed in range(CASES):
            rows = random_event(random.Random(seed))
            self.solver.load_rows(rows)
            report = self.solver.diagnose()
            groups = report["parts"] if report["status"] == "parts_blocked" else [report]
            if len(groups) != 1:
                continue
            for fix in groups[0].get("fixes", []):
                if fix["constraint"] not in COLUMN:
                    continue
                who = {k: fix[k] for k in ("supplier", "part") if fix.get(k)}
                change = {**who, COLUMN[fix["constraint"]]: fix["enough"]}
                fixed = self.solver.solve(changes=[change])
                if report["status"] == "parts_blocked" and fixed is None:
                    continue  # enough for the part, but the rules across parts still object
                with self.subTest(seed=seed, fix=fix):
                    self.assertIsNotNone(fixed)
                    if "tco" in fix:
                        self.assertAlmostEqual(fixed["tco"], fix["tco"], places=6)
                    checked += 1
        self.assertGreater(checked, 10)

    def test_lead_time_conflicts_list_every_way_out(self):
        checked = 0
        for seed in range(CASES):
            rng = random.Random(seed)
            rows = [{**r, "lead_time": rng.randint(10, 60), "max_lead_time": 40} for r in random_event(rng)]
            self.solver.load_rows(rows)
            report = self.solver.diagnose()
            for fix in report.get("fixes_for_all", []):
                if fix["constraint"] == "max_lead_time":
                    fixed = self.solver.solve(changes=[{"max_lead_time": fix["enough"]}])
                    self.assertAlmostEqual(fixed["tco"], fix["tco"], places=6)
            if report["status"] != "portfolio_blocked":
                continue
            self.assertTrue(report["complete"])
            found = {f["part"]: f for f in report["fixes"] if f["constraint"] == "max_lead_time"}
            parts = {r["part"] for r in rows}
            for part in [*parts, None]:
                who = {"part": part} if part else {}
                with self.subTest(seed=seed, part=part):
                    dropped = self.solver.solve(changes=[{**who, "max_lead_time": None}])
                    if len(parts) == 1 and part is None:
                        continue  # one part: the same rule as the part's own
                    self.assertEqual(dropped is not None, part in found)
                    if part in found:
                        enough = found[part]["enough"]
                        fixed = self.solver.solve(changes=[{**who, "max_lead_time": enough}])
                        self.assertAlmostEqual(fixed["tco"], found[part]["tco"], places=6)
                        self.assertIsNone(self.solver.solve(changes=[{**who, "max_lead_time": enough - 1}]))
                        checked += 1
        self.assertGreater(checked, 3)

    def test_keeping_the_award_is_priced_at_the_new_prices(self):
        checked = 0
        for seed in range(CASES // 2):
            rows = random_event(random.Random(seed))
            self.solver.load_rows(rows)
            dearer = [{**r, "fixed_cost": r.get("fixed_cost", 0) + 3} if r["supplier"] == "A" else r for r in rows]
            changes = [{"supplier": "A", "part": r["part"], "fixed_cost": r["fixed_cost"]}
                       for r in dearer if r["supplier"] == "A"]
            now, then = self.solver.compare_scenarios(
                [{"name": "now", "changes": []}, {"name": "then", "changes": changes}], keep_award=True)["results"]
            if now["status"] != "ok":
                continue
            got = {(a["part"], s["supplier"]): s["qty"] for a in now["allocations"] for s in a["suppliers"]}
            award = [got.get((r["part"], r["supplier"]), 0) for r in rows]
            with self.subTest(seed=seed):
                self.assertAlmostEqual(then["kept_award_tco"], float(total_cost(dearer, award)), places=6)
                self.assertGreaterEqual(then["kept_award_tco"], then["tco"] - 1e-6)
                checked += 1
        self.assertGreater(checked, 20)

    def test_a_winning_quote_is_exactly_where_winning_starts(self):
        checked = 0
        for seed in range(CASES // 4):
            rows = random_event(random.Random(seed))
            self.solver.load_rows(rows)
            for t in self.solver.targets().get("targets", []):
                if t["winning_quote"] <= 0.02 or "price_breaks" in str(
                    [r for r in rows if (r["supplier"], r["part"]) == (t["supplier"], t["part"])]
                ):
                    continue
                who = {"supplier": t["supplier"], "part": t["part"]}
                today = self.solver.solve()["tco"]
                with self.subTest(seed=seed, **who):
                    below = self.solver.solve(changes={**who, "unit_cost": f"{t['winning_quote'] - 0.01:.6f}"})
                    above = self.solver.solve(changes={**who, "unit_cost": f"{t['winning_quote'] + 0.01:.6f}"})
                    self.assertLess(below["tco"], today)
                    self.assertAlmostEqual(above["tco"], today)
                    checked += 1
        self.assertGreater(checked, 20)


if __name__ == "__main__":
    unittest.main()
