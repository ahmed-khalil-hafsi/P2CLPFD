"""
Is the answer right? Every case here is also solved by trying every award.

The checker below knows the rules but shares no code with the engine, so the
two agreeing on hundreds of random events is evidence about both.
"""

import itertools
import random
import subprocess
import unittest
from fractions import Fraction
from math import ceil, floor

from p2clpfd import Solver
from p2clpfd.engine import SERVER, find_swipl

CASES = 400

#: Rule names in answers -> the column that sets them.
COLUMN = {
    "capacity": "capacity", "moq": "moq", "share_max": "share_max", "share_min": "share_min",
    "min_suppliers": "min_suppliers", "max_suppliers": "max_suppliers",
    "global_capacity": "global_capacity", "max_global_share": "global_share_cap",
    "min_award": "min_award_pct", "max_lead_time": "max_lead_time",
    "spend_cap": "spend_cap", "spend_share_cap": "spend_share_cap", "min_total_award": "min_total_award",
    "group_share_min": "group_share_min", "group_share_max": "group_share_max",
    "max_total_suppliers": "max_total_suppliers",
}


def who_of(rule: dict) -> dict:
    """Whom a rule in an answer applies to, as a change names them."""
    return {k: rule[k] for k in ("supplier", "part", "group") if rule.get(k)}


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
        if rng.random() < 0.12:
            extra["spend_share_cap"] = rng.choice([35, 45, 60, 75])
        if rng.random() < 0.08:
            extra["spend_cap"] = rng.randint(20, 90)
        if rng.random() < 0.12:
            extra["min_total_award"] = rng.randint(15, 70)
        if "rebate_pct" not in extra and rng.random() < 0.2:
            low = rng.choice([2, 5, 10])
            first = rng.randint(15, 50)
            extra["spend_rebates"] = f"{first}:{low}; {first + rng.randint(5, 40)}:{low + rng.choice([3, 10])}"
        elif "rebate_pct" not in extra and rng.random() < 0.1:
            extra["volume_rebates"] = "3:5; 6:15"
        everywhere[s] = extra
    if rng.random() < 0.2:
        rule = rng.choice([{"group_share_min": rng.choice([20, 40])}, {"group_share_max": rng.choice([30, 55])}])
        for s in rng.sample(suppliers, rng.randint(1, len(suppliers) - 1)):
            everywhere[s].update(group="g", **rule)
    if rng.random() < 0.12:
        for s in suppliers:
            everywhere[s]["max_total_suppliers"] = rng.randint(1, 2) if s == "A" else everywhere["A"]["max_total_suppliers"]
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


def with_bundles(rng: random.Random, rows: list[dict]) -> list[dict]:
    """The same event, with some suppliers also quoting a price for parts together."""
    parts = list(dict.fromkeys(r["part"] for r in rows))
    out = list(rows)
    for s in dict.fromkeys(r["supplier"] for r in rows):
        for name in ["x", "y"][: rng.choice([0, 1, 1, 2])]:
            for part in parts if rng.random() < 0.8 else parts[:1]:
                old = next(r for r in rows if r["part"] == part and r["supplier"] == s)
                price = Fraction(str(old.get("unit_cost") or old["price_breaks"].split(":")[1].split(";")[0]))
                row = {k: v for k, v in old.items() if k not in ("unit_cost", "price_breaks", "moq", "fixed_cost")}
                row.update(bundle=name, unit_cost=float(price - rng.randint(-2, 10) / Fraction(4)))
                if rng.random() < 0.6:
                    row["moq"] = rng.randint(1, 4)
                if rng.random() < 0.2:
                    row["fixed_cost"] = rng.randint(1, 9)
                out.append(row)
    for s in {r["supplier"] for r in out if "bundle" in r}:
        if rng.random() < 0.3:  # nothing but bundles from this one
            out = [r for r in out if r["supplier"] != s or "bundle" in r]
    order = {p: i for i, p in enumerate(parts)}
    return sorted(out, key=lambda r: order[r["part"]])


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
    if qty == 0:
        return True
    return (
        qty >= row.get("moq", demand if "bundle" in row else 1)
        and qty * 100 >= row.get("min_award_pct", 0) * demand
        and qty <= row.get("capacity", demand)
        and qty * 100 <= row.get("share_max", 100) * demand
    )


def promised(rows: list[dict], split: tuple[int, ...]) -> bool:
    """One quote per supplier at most, and every minimum share kept."""
    got: dict[str, int] = {}
    for r, q in zip(rows, split):
        if q and got.get(r["supplier"]):
            return False
        got[r["supplier"]] = got.get(r["supplier"], 0) + q
    return all(got[r["supplier"]] * 100 >= r.get("share_min", 0) * r["demand"] for r in rows)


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
            and promised(rows, split)
            and rows[0].get("min_suppliers", 1) <= used <= rows[0].get("max_suppliers", len(rows))
            and all(legal(r, q) for r, q in zip(rows, split))
            and (not step or all(on_grid(q, demand, step) for q in split))
        ):
            out.append(split)
    return out


def rebate(rule: dict, units: int, spend: Fraction) -> int:
    """% off a supplier's bill at this total."""
    levels = []
    if units >= rule.get("rebate_threshold", units + 1):
        levels.append(rule["rebate_pct"])
    for column, reached in (("volume_rebates", units), ("spend_rebates", spend)):
        for level in filter(None, rule.get(column, "").split(";")):
            at, pct = level.split(":")
            if reached >= int(at):
                levels.append(int(pct))
    return max(levels, default=0)


def total_cost(rows: list[dict], award: list[int]):
    """What an award costs, or None when it breaks a rule across parts."""
    volume = sum({r["part"]: r["demand"] for r in rows}.values())
    spends, total, group = {}, Fraction(0), Fraction(0)
    for row, q in zip(rows, award):
        if q and "bundle" in row:
            name = (row["supplier"], row["bundle"])
            if any(not x for r, x in zip(rows, award) if (r["supplier"], r.get("bundle")) == name):
                return None
    for supplier in {r["supplier"] for r in rows}:
        mine = [(r, q) for r, q in zip(rows, award) if r["supplier"] == supplier]
        rule, units = mine[0][0], sum(q for _, q in mine)
        if units > rule.get("global_capacity", units) or units * 100 > rule.get("global_share_cap", 100) * volume:
            return None
        spend = sum(cost_of(r, q) for r, q in mine)
        if units and spend < rule.get("min_total_award", 0) or spend > rule.get("spend_cap", spend):
            return None
        spends[supplier] = spend
        group += spend if "group" in rule else 0
        total += spend * (100 - rebate(rule, units, spend)) / 100
    paid = sum(spends.values())
    for rule in {r["supplier"]: r for r in rows}.values():
        if spends[rule["supplier"]] * 100 > rule.get("spend_share_cap", 100) * paid:
            return None
        if not rule.get("group_share_min", 0) * paid <= group * 100 <= rule.get("group_share_max", 100) * paid and "group" in rule:
            return None
        if sum(1 for r in spends if any(q for x, q in zip(rows, award) if x["supplier"] == r)) > rule.get(
                "max_total_suppliers", len(spends)):
            return None
    return total


def broken_rules(rows: list[dict], split: tuple[int, ...], row: dict, qty: int) -> set[str]:
    """Which rules one award breaks, of those an exception can be made to."""
    demand, bundle = row["demand"], "bundle" in row
    checks = {
        "max_lead_time": row.get("lead_time", 0) > row.get("max_lead_time", 99),
        "min_suppliers": sum(1 for q in split if q) < row.get("min_suppliers", 1),
        "share_max": qty * 100 > row.get("share_max", 100) * demand,
        "min_award_pct": qty * 100 < row.get("min_award_pct", 0) * demand,
        "capacity": qty > row.get("capacity", demand),
        "moq": not bundle and qty < row.get("moq", 1),
    }
    return {rule for rule, broken in checks.items() if broken}


def cheapest_by_exceptions(rows: list[dict], rules: list[str], per: str = "award") -> dict[int, Fraction]:
    """For every number of exceptions, the cheapest award that makes exactly that many."""
    options = []
    for part in dict.fromkeys(r["part"] for r in rows):
        mine, splits = [r for r in rows if r["part"] == part], []
        demand = mine[0]["demand"]
        for split in itertools.product(range(demand + 1), repeat=len(mine)):
            used = sum(1 for q in split if q)
            if sum(split) != demand or not promised(mine, split) or used > mine[0].get("max_suppliers", used):
                continue
            broken = [broken_rules(mine, split, r, q) for r, q in zip(mine, split) if q]
            if any(q and "bundle" in r and q < r.get("moq", demand) for r, q in zip(mine, split)):
                continue
            if all(b <= set(rules) for b in broken):
                made = sum(1 for b in broken if b)
                splits.append((split, min(made, 1) if per == "part" else made))
        options.append(splits)
    best: dict[int, Fraction] = {}
    for combo in itertools.product(*options):
        cost = total_cost(rows, [q for split, _ in combo for q in split])
        made = sum(n for _, n in combo)
        if cost is not None and (made not in best or cost < best[made]):
            best[made] = cost
    return best


def brute_force(rows: list[dict], step: int = 0):
    parts = list(dict.fromkeys(r["part"] for r in rows))
    options = [legal_splits([r for r in rows if r["part"] == p], step) for p in parts]  # rows are in part order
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

    def test_bundles_are_won_whole_or_not_at_all(self):
        feasible = used = 0
        for seed in range(CASES):
            rng = random.Random(seed)
            rows = with_bundles(rng, random_event(rng))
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
                got = {(a["part"], s["supplier"], s.get("bundle")): s["qty"]
                       for a in answer["allocations"] for s in a["suppliers"]}
                award = [got.get((r["part"], r["supplier"], r.get("bundle")), 0) for r in rows]
                self.assertEqual(total_cost(rows, award), best)
                used += any(s.get("bundle") for a in answer["allocations"] for s in a["suppliers"])
        self.assertGreater(feasible, CASES // 3)
        self.assertGreater(used, CASES // 10)

    def test_a_plan_of_one_period_is_the_award(self):
        """Rules across parts hold over time too. With one period the two must agree."""
        left_out = {"share_min", "share_max", "min_award_pct", "min_suppliers", "max_suppliers", "dual_source", "fixed_cost"}
        feasible = 0
        for seed in range(CASES // 3):
            rows = [{k: v for k, v in r.items() if k not in left_out} for r in random_event(random.Random(seed))]
            with self.subTest(seed=seed, rows=rows):
                self.solver.load_rows(rows)
                award = self.solver.solve()
                self.solver.load_rows([{**r, "period": 1} for r in rows])
                plan = self.solver.solve_multiperiod()
                self.assertEqual(award and award["tco"], plan and plan["tco"])
                feasible += award is not None
        self.assertGreater(feasible, CASES // 6)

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
                change = {**who_of(lever), COLUMN[lever["constraint"]]: lever["relaxed_limit"]}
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
                change = {**who_of(fix), COLUMN[fix["constraint"]]: fix["enough"]}
                fixed = self.solver.solve(changes=[change])
                if report["status"] == "parts_blocked" and fixed is None:
                    continue  # enough for the part, but the rules across parts still object
                with self.subTest(seed=seed, fix=fix):
                    self.assertIsNotNone(fixed)
                    if "tco" in fix:
                        self.assertAlmostEqual(fixed["tco"], fix["tco"], places=6)
                    checked += 1
        self.assertGreater(checked, 10)

    def test_exceptions_are_the_fewest_and_the_cheapest(self):
        needed = saved = nothing = 0
        for seed in range(CASES):
            rng = random.Random(seed)
            rows = random_event(rng)
            if seed % 4 == 0:
                rows = with_bundles(rng, rows)
            rows = [{**r, "lead_time": rng.randint(10, 60), "max_lead_time": 40} for r in rows]
            for s in {(r["supplier"], r["part"]) for r in rows}:  # a supplier has one lead time per part
                same = [r for r in rows if (r["supplier"], r["part"]) == s]
                for r in same:
                    r["lead_time"] = same[0]["lead_time"]
            rules = rng.sample(["max_lead_time", "min_suppliers", "share_max", "min_award_pct", "capacity", "moq"],
                               rng.randint(1, 4))
            per = rng.choice(["award", "part"])
            with self.subTest(seed=seed, rules=rules, per=per, rows=rows):
                self.solver.load_rows(rows)
                best = cheapest_by_exceptions(rows, rules, per)
                answer = self.solver.exceptions(rules, counts=list(range(20)), per=per)
                self.assertTrue(answer["complete"])
                if not best:
                    self.assertEqual((answer["status"], answer["options"]), ("infeasible", []))
                    nothing += 1
                    continue
                expected, least = [], None
                for made in sorted(best):
                    if least is None or best[made] < least:
                        least = best[made]
                        expected.append((made, float(least)))
                self.assertEqual(answer["fewest"], expected[0][0])
                self.assertEqual(len(answer["options"]), len(expected))
                for option, (made, cost) in zip(answer["options"], expected):
                    self.assertTrue(option["optimal"])
                    self.assertAlmostEqual(option["tco"], cost, places=6)
                    broken = option["awards_that_break_a_rule"]
                    self.assertEqual(option["exceptions"], len({a["part"] for a in broken} if per == "part" else broken))
                    if option is not answer["options"][-1]:
                        self.assertEqual(option["exceptions"], made)
                needed += answer["fewest"] > 0
                saved += len(expected) > 1
        self.assertGreater(min(needed, saved, nothing), CASES // 20)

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
        for seed in range(CASES // 2):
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

    def test_a_settled_price_is_final_even_if_time_ran_out(self):
        """Asked of the engine directly: which quote time runs out on is not up to the test."""
        ops = SERVER.with_name("ops.pl").as_posix()
        for state, final in (("in(-1r100, 0-a)", True), ("in(499r100, 5-a)", True), ("in(4, 5-a)", False),
                             ("in(-1r100, 1r100-a)", False)):
            goal = f"use_module('{ops}'), ops:settled(1r100, {state}, S), functor(S, F, _), write(F)"
            out = subprocess.run([find_swipl(), "-f", "none", "-q", "-g", goal, "-t", "halt"],
                                 capture_output=True, text=True, timeout=60)
            with self.subTest(state=state):
                self.assertEqual(out.stdout, "won" if final else "in", out.stderr)

    def test_a_price_cut_short_wins_and_the_one_above_it_loses(self):
        rng = random.Random(1)
        rows = [{"part": f"p{p}", "supplier": f"s{s}", "demand": demand, "unit_cost": round(price * rng.uniform(0.8, 1.2)),
                 "spend_share_cap": 30}
                for p, demand, price in ((p, rng.randint(100, 5000), rng.randint(20, 500)) for p in range(30))
                for s in range(5)]
        self.solver.load_rows(rows)
        today = self.solver.solve()["tco"]
        report = self.solver.targets(limit=1000, time_limit=5)
        short = [t for t in report["targets"] if not t["exact"] and t["winning_quote"] > 1]
        self.assertGreater(len(short), 3)
        for t in short[:: len(short) // 3]:
            with self.subTest(target=t):
                self.assertGreater(t["winning_quote_below"], t["winning_quote"])
                who = {"supplier": t["supplier"], "part": t["part"]}
                wins = self.solver.solve(changes={**who, "unit_cost": f"{t['winning_quote'] - 0.01:.6f}"})
                loses = self.solver.solve(changes={**who, "unit_cost": f"{t['winning_quote_below']:.6f}"})
                self.assertLess(wins["tco"], today)
                self.assertGreaterEqual(loses["tco"], today - 1e-6)

    def test_every_quote_that_could_win_gets_a_winning_price(self):
        """Limits on spend move with the price, which once made some quotes vanish from the list."""
        checked = 0
        for seed in range(CASES // 2):
            rows = random_event(random.Random(seed))
            self.solver.load_rows(rows)
            today = self.solver.solve()
            if today is None:
                continue
            won = {(s["supplier"], a["part"]) for a in today["allocations"] for s in a["suppliers"] if s["qty"]}
            report = self.solver.targets(limit=100)
            self.assertEqual(report["not_priced"], 0)
            priced = {(t["supplier"], t["part"]) for t in report["targets"] if t["winning_quote"] > 0}
            for r in rows:
                who = {k: r[k] for k in ("supplier", "part")}
                if (r["supplier"], r["part"]) in won | priced or "price_breaks" in r:
                    continue
                with self.subTest(seed=seed, **who):
                    # Even a gift changes nothing.
                    gift = self.solver.solve(changes={**who, "unit_cost": 0})
                    self.assertGreaterEqual(gift["tco"] if gift else today["tco"], today["tco"] - 1e-6)
                    checked += 1
        self.assertGreater(checked, 20)


if __name__ == "__main__":
    unittest.main()
