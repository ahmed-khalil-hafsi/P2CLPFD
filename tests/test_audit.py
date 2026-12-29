"""
Does `verify` catch a wrong award, and only a wrong one?

The check in p2clpfd.audit shares no code with the engine, so it also gives a
second opinion on hundreds of the engine's answers.
"""

import copy
import json
import os
import random
import unittest

from p2clpfd import Solver
from p2clpfd.audit import check, read_record, verify
from p2clpfd.errors import DataError

from .helpers import ADVANCED, SAMPLE, cli, cli_json, write
from .test_optimality import random_event, with_bundles

GATED = """\
part,supplier,demand,unit_cost,region,fx_rate,logistics_cost,otif,min_otif,certifications,required_certs,lead_time,max_lead_time,route,route_capacity,route_share_cap
p,a,100,10,eu,110,0.5,98,95,iso;iatf,iso,10,20,strait,60,70
p,b,100,12,us,100,1,99,,iso,,15,,strait,,
p,c,100,14,us,,,97,,iso,,20,,,,
p,d,100,1,us,,,90,,iso,,5,,,,
"""


def codes(result):
    return {c["name"]: c["result"] for c in result["checks"]}


class TestCheck(unittest.TestCase):
    def test_agrees_with_the_engine_on_random_events(self):
        rng = random.Random(11)
        solved = 0
        with Solver() as solver:
            for _ in range(300):
                rows = random_event(rng)
                solver.load_rows(with_bundles(rng, rows) if rng.random() < 0.4 else rows)
                step = rng.choice([None, None, 25])
                solver.set_award_grid(step)
                award = solver.solve()
                if award is None:
                    continue
                solved += 1
                found = check(solver.event, award, solver.award_grid)
                self.assertEqual(found["problems"], [])
                self.assertEqual(found["not_checked"], [])
        self.assertGreater(solved, 120)

    def test_moving_one_unit_is_noticed(self):
        rng = random.Random(12)
        tried = 0
        with Solver() as solver:
            while tried < 100:
                solver.load_rows(random_event(rng))
                award = solver.solve()
                if award is None:
                    continue
                forged = copy.deepcopy(award)
                rng.choice(rng.choice(forged["allocations"])["suppliers"])["qty"] += 1
                self.assertTrue(check(solver.event, forged)["problems"])
                cheaper = {**award, "tco": award["tco"] - 1}
                self.assertTrue(check(solver.event, cheaper)["problems"])
                tried += 1

    def test_rules_on_spend_and_bundles(self):
        """Each rule is added to an award that was made without it."""
        cheap = "part,supplier,demand,unit_cost,group,bundle\np,a,100,10,local,\np,b,100,12,far,\nq,a,100,10,local,\nq,b,100,12,far,\n"
        with Solver() as solver:
            solver.load_text(cheap)
            award = solver.solve()
            self.assertEqual(award["tco"], 2000)
            for change, words in [
                ({"supplier": "a", "spend_cap": 1500}, "above the limit of 1,500"),
                ({"supplier": "a", "spend_share_cap": 60}, "more than 60% of the spend"),
                ({"supplier": "a", "min_total_award": 2500}, "below the 2,500"),
                ({"group": "local", "group_share_max": 50}, "Group local has more than 50%"),
                ({"group": "far", "group_share_min": 10}, "Group far has less than 10%"),
                ({"supplier": "a", "spend_rebates": "1000:5"}, "adds up to 1,900"),
            ]:
                solver.load_text(cheap)
                solver.correct(change)
                self.assertIn(words, " ".join(check(solver.event, award)["problems"]))
            solver.load_text(cheap)
            solver.correct({"max_total_suppliers": 1})
            split = copy.deepcopy(award)
            split["allocations"][1]["suppliers"][0].update(supplier="b", unit_cost=12, subtotal=1200)
            self.assertIn("2 suppliers are used", " ".join(check(solver.event, split)["problems"]))

            solver.load_text(cheap + "p,b,100,9,far,both\nq,b,100,9,far,both\n")
            award = solver.solve()
            self.assertEqual((award["tco"], check(solver.event, award)["problems"]), (1800, []))
            del award["allocations"][1]["suppliers"][0]["bundle"]
            award["allocations"][1]["suppliers"][0].update(unit_cost=12, subtotal=1200)
            self.assertIn("bundle both without winning q", " ".join(check(solver.event, award)["problems"]))

    def test_qualification_regions_and_routes(self):
        with Solver() as solver:
            solver.load_text(GATED)
            award = solver.solve()
            self.assertEqual(check(solver.event, award), {"problems": [], "not_checked": [], "tco": award["tco"]})
            row = award["allocations"][0]["suppliers"][0]
            row.update(supplier="d", unit_cost=2, subtotal=2 * row["qty"])
            self.assertIn("on-time delivery", " ".join(check(solver.event, award)["problems"]))
            solver.solve()
            all_to_a = {"tco": 1150, "allocations": [{"part": "p", "suppliers": [
                {"supplier": "a", "qty": 100, "unit_cost": 11.5, "subtotal": 1150, "fixed_cost": 0}]}]}
            self.assertIn("route strait carries 100", " ".join(check(solver.event, all_to_a)["problems"]))

    def test_a_rule_it_does_not_know_is_named(self):
        with Solver(SAMPLE) as solver:
            award = solver.solve()
            solver.event.facts[("rule_of_tomorrow", "x")] = 1
            self.assertEqual(check(solver.event, award)["not_checked"], ["rule_of_tomorrow"])


class TestVerify(unittest.TestCase):
    def report(self, source, *options, suffix=".html"):
        path = write(self, "", suffix)
        cli("report", source, "-o", path, *options)
        return path

    def test_a_report_holds_against_its_file(self):
        for source in (SAMPLE, ADVANCED):
            result = cli_json("verify", self.report(source), source)
            self.assertEqual(result["status"], "ok")
            self.assertEqual(set(codes(result).values()), {"passed"})

    def test_the_award_step_is_remembered(self):
        result = cli_json("verify", self.report(SAMPLE, "--increment", "25"), SAMPLE)
        self.assertEqual(result["status"], "ok")

    def test_a_json_report_works_too(self):
        self.assertEqual(verify(self.report(SAMPLE, "--json", suffix=".json"), SAMPLE)["status"], "ok")

    def test_a_changed_file_is_noticed(self):
        with open(SAMPLE, encoding="utf-8") as fh:
            changed = write(self, fh.read().replace("250", "251"))
        result = cli_json("verify", self.report(SAMPLE), changed, expect=1)
        self.assertEqual(codes(result)["same file"], "failed")
        self.assertEqual(codes(result)["rules and total"], "failed")

    def test_a_legal_award_that_is_not_the_cheapest_is_noticed(self):
        rows = "part,supplier,demand,unit_cost\np,a,10,1\np,b,10,2\n"
        source = write(self, rows)
        path = self.report(source, "--json", suffix=".json")
        with open(path, encoding="utf-8") as fh:
            record = json.load(fh)
        record["allocation"]["allocations"] = [{"part": "p", "suppliers": [
            {"supplier": "b", "qty": 10, "unit_cost": 2, "subtotal": 20, "fixed_cost": 0}]}]
        record["allocation"]["tco"] = 20
        result = verify(write(self, json.dumps(record), ".json"), source)
        self.assertEqual(codes(result), {"same file": "passed", "rules and total": "passed", "cheapest": "failed"})

    def test_works_without_prolog(self):
        result = cli("verify", self.report(SAMPLE), SAMPLE, "--no-solve", env={"P2CLPFD_SWIPL": "no-such-program"})
        self.assertIn("not checked", result.stdout)

    def test_corrections_are_applied_and_listed(self):
        from p2clpfd import report
        with Solver(SAMPLE) as solver:
            solver.correct([{"supplier": "supplier2", "unit_cost": "+10%"}])
            page = report.render_html(report.build(solver, SAMPLE))
        self.assertIn("Changed after reading the file", page)
        self.assertEqual(verify(write(self, page, ".html"), SAMPLE)["status"], "ok")

    def test_what_narrows_the_claim_is_said(self):
        source = write(self, "part,supplier,demand,unit_cost\np,a,10,1\np,b,10,2\nq,a,,1\n")
        from p2clpfd import report
        with Solver(source) as solver:
            exclude = {"supplier": "a", "part": "p", "exclude": True}
            solver.correct(exclude)
            exclude["supplier"] = "b"  # reusing the dict must not change the record
            solver.set_award_grid(50)
            page = write(self, report.render_html(report.build(solver, source)), ".html")
        said = cli("verify", page, source).stdout
        for words in ('"supplier": "a"', "steps of 50%", "after the changes", "NOT INCLUDED"):
            self.assertIn(words, said)

    def test_hiding_a_missing_part_is_noticed(self):
        source = write(self, "part,supplier,demand,unit_cost\np,a,10,1\nq,a,,1\n")
        with open(self.report(source, "--json", suffix=".json"), encoding="utf-8") as fh:
            record = json.load(fh)
        del record["allocation"]["left_out"]
        self.assertEqual(verify(write(self, json.dumps(record), ".json"), source)["status"], "failed")

    def test_names_cannot_break_out_of_the_record(self):
        source = write(self, 'part,supplier,demand,unit_cost\np,"</pre><script>x</script>&lt;",10,1\n')
        path = self.report(source)
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn("<script", fh.read())
        self.assertEqual(verify(path, source)["status"], "ok")

    def test_the_record_does_not_hold_folders(self):
        path = self.report(SAMPLE)
        self.assertNotIn("path", read_record(path)["source"])
        with open(path, encoding="utf-8") as fh:
            self.assertNotIn(os.path.dirname(SAMPLE), fh.read())

    def test_damaged_records_give_a_message(self):
        for award in ({"tco": 1}, {"tco": "x", "allocations": []}, {"tco": 1, "allocations": [1]}, {"allocations": []}, 5,
                      {"tco": 1, "allocations": [{"part": "part1", "suppliers": [{"supplier": "supplier2"}]}]}):
            damaged = write(self, json.dumps({"source": {}, "allocation": award}), ".json")
            with self.assertRaises(DataError, msg=award):
                if verify(damaged, SAMPLE)["status"] == "failed":
                    raise DataError("noticed")

    def test_other_files_are_refused(self):
        for text in ("<html></html>", "[]", '{"a": 1}', "[" * 100_000):
            with self.assertRaises(DataError):
                verify(write(self, text, ".html"), SAMPLE)


if __name__ == "__main__":
    unittest.main()
