"""The command line, run for real: arguments, exit codes, JSON and text."""

import contextlib
import io
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from p2clpfd.cli import main
from p2clpfd.engine import find_swipl
from tests.helpers import ADVANCED, BLOCKED, MCU_EVENT, SAMPLE, TINY, TINY_MULTIPERIOD, cli, cli_json, write

NO_AWARD, BAD_INPUT = 1, 2


class TestSolve(unittest.TestCase):
    def test_the_documented_answers_do_not_drift(self):
        # The README quotes these.
        self.assertEqual(cli_json("solve", SAMPLE)["tco"], 19534)
        self.assertEqual(cli_json("solve", ADVANCED)["tco"], 50125.2)
        self.assertEqual(cli_json("solve", TINY)["tco"], 367)

    def test_text_and_json_agree(self):
        out = cli("solve", SAMPLE).stdout
        self.assertIn("19,534", out)
        self.assertIn("Proven: no cheaper award", out)

    def test_a_million_units_take_no_longer_than_ten(self):
        award = cli_json("solve", write(self, MCU_EVENT))
        self.assertEqual(award["tco"], 87_200_000)
        self.assertTrue(award["optimal"])
        self.assertLess(award["seconds"], 1)

    def test_a_budget_is_a_limit_not_a_target(self):
        self.assertEqual(cli_json("solve", TINY, "--max-cost", 367)["tco"], 367)
        self.assertEqual(cli_json("solve", TINY, "--max-cost", 366, expect=NO_AWARD)["status"], "over_budget")

    def test_round_steps_are_admitted_in_the_claim(self):
        out = cli("solve", write(self, MCU_EVENT.replace("1000000", "333")), "--increment", 5).stdout
        self.assertIn("steps of 5%", out)
        self.assertNotIn("steps", cli("solve", TINY).stdout)

    def test_a_step_must_divide_100(self):
        self.assertIn("must divide 100", cli("solve", TINY, "--increment", 7, expect=BAD_INPUT).stderr)

    def test_reads_stdin(self):
        self.assertEqual(cli_json("solve", "-", stdin=MCU_EVENT)["tco"], 87_200_000)

    def test_a_file_alone_gives_the_advice(self):
        out = cli(SAMPLE).stdout
        self.assertIn("19,534", out)
        self.assertIn("Verdict", out)


class TestNoAward(unittest.TestCase):
    def test_every_command_says_so_with_exit_1(self):
        path = write(self, BLOCKED)
        for command in (["solve"], ["advise"], ["sensitivity"], ["targets"], ["diagnose"], ["trace"]):
            with self.subTest(command=command):
                cli(*command, path, expect=NO_AWARD)

    def test_every_answer_carries_the_doubts_about_the_file(self):
        path = write(self, "part,supplier,demand,unit_cost\na,Acme GmbH,10,4\nb,ACME,10,4\n")
        for command in (["solve"], ["sensitivity"], ["targets"], ["rules"], ["why"]):
            with self.subTest(command=command[0]):
                named = ["ACME", "b"] if command == ["why"] else []
                self.assertEqual(len(cli_json(*command, path, *named)["data_warnings"]), 1)
                fixed = cli_json(*command, path, *named, "--fix", "supplier='Acme GmbH' rename=ACME")
                self.assertNotIn("data_warnings", fixed)
        self.assertIn("Check the data before you use this", cli("solve", path).stdout)
        self.assertNotIn("Check the data before", cli("solve", TINY).stdout)

    def test_diagnose_gives_the_smallest_fix(self):
        report = cli_json("diagnose", write(self, BLOCKED), expect=NO_AWARD)
        fixes = {f["supplier"]: f["enough"] for f in report["parts"][0]["fixes"]}
        self.assertEqual(fixes, {"a": 7, "b": 6})


class TestTightLimits(unittest.TestCase):
    def test_a_limit_with_no_room_at_all_still_gets_its_ways_out(self):
        """Four suppliers and 25% of spend each is an equation in whole units: hard to settle, easy to loosen."""
        rows = "part,supplier,demand,unit_cost\n" + "".join(
            f"p{p},s{s},{331 + 97 * p},{(7 * p + 13 * s) % 11 + 20.37 + s}\n" for p in range(8) for s in range(4))
        report = cli_json("diagnose", write(self, rows), "--fix", "spend_share_cap=25", "--time-limit", 8, expect=NO_AWARD)
        self.assertTrue(report["fixes"])


class TestExceptions(unittest.TestCase):
    SLOW = (
        "part,supplier,demand,unit_cost,lead_time,capacity\n"
        "valve,acme,100,10,60,\nvalve,borex,100,14,50,\n"
        "pump,acme,50,20,60,\npump,borex,50,30,20,\n"
    )

    def test_the_fewest_come_first_and_more_only_if_they_save(self):
        path = write(self, self.SLOW)
        report = cli_json("exceptions", path, "--fix", "max_lead_time=30")
        self.assertEqual(report["fewest"], 1)
        self.assertEqual([(o["exceptions"], o["tco"]) for o in report["options"]], [(1, 2500), (2, 2000)])
        made = report["options"][0]["awards_that_break_a_rule"]
        self.assertEqual(made, [{"part": "valve", "supplier": "acme", "qty": 100,
                                 "breaks": [{"constraint": "max_lead_time", "actual": 60, "limit": 30}]}])
        out = cli("exceptions", path, "--fix", "max_lead_time=30").stdout
        self.assertIn("The fewest exceptions that allow one: 1.", out)
        self.assertIn("valve from acme, 100 units: lead time 60 days, limit 30 days", out)

    def test_two_slow_suppliers_on_one_part_are_one_part(self):
        path = write(self, self.SLOW.replace("60,\nvalve", "60,60\nvalve"))  # neither can deliver all valves in time
        fix = ("--fix", "max_lead_time=30", "--count", 1, "--count", 2)
        self.assertEqual(cli_json("exceptions", path, *fix)["fewest"], 1)  # borex alone, at a higher price
        report = cli_json("exceptions", path, *fix, "--per", "part")
        self.assertEqual([(o["exceptions"], o["tco"], len(o["awards_that_break_a_rule"])) for o in report["options"]],
                         [(1, 2660, 2), (2, 2160, 3)])
        self.assertIn("With 1 part:", cli("exceptions", path, *fix, "--per", "part").stdout)

    def test_where_a_rule_that_can_hold_costs_most(self):
        report = cli_json("exceptions", write(self, self.SLOW), "--fix", "min_suppliers=2", "--count", 1)
        self.assertEqual(report["fewest"], 0)
        self.assertEqual([(o["exceptions"], o["tco"]) for o in report["options"]], [(0, 2014), (1, 2004), (2, 2000)])

    def test_nothing_to_except(self):
        self.assertIn("No exception is needed", cli("exceptions", write(self, self.SLOW)).stdout)

    def test_other_rules_still_hold(self):
        path = write(self, self.SLOW)
        out = cli("exceptions", path, "--fix", "global_share_cap=10", expect=NO_AWARD).stdout
        self.assertIn("however many exceptions", out)

    def test_only_rules_that_can_be_broken_in_one_place(self):
        cli("exceptions", TINY, "--rule", "global_share_cap", expect=BAD_INPUT)


class TestQuestions(unittest.TestCase):
    def test_why_prices_a_loser(self):
        out = cli("why", SAMPLE, "supplier1", "part1", "--share", 20).stdout
        self.assertIn("wins none of part1", out)
        self.assertIn("4,750 more", out)

    def test_why_rejects_a_name_it_does_not_know(self):
        self.assertIn("supplier1", cli("why", SAMPLE, "suplier1", "part1", expect=BAD_INPUT).stderr)

    def test_whatif_typed_as_changes(self):
        report = cli_json("whatif", SAMPLE, "no cap: supplier=supplier2 global_share_cap=none")
        self.assertEqual([r["tco"] for r in report["results"]], [19534, 13742])
        self.assertEqual(report["deltas"][0]["delta"], -5792)

    def test_whatif_still_reads_the_older_form(self):
        report = cli_json("scenarios", TINY, "-s", 'C +10% on MCC:[{"cost_delta": ["beta", "bolt", -20]}]')
        self.assertEqual(report["results"][1]["name"], "C +10% on MCC")
        self.assertLess(report["deltas"][0]["delta"], 0)

    def test_an_unknown_change_is_an_error_not_ignored(self):
        cli("whatif", TINY, "supplier=beta unit_csot=5", expect=BAD_INPUT)
        cli("whatif", TINY, 'x:[{"cost_detla": ["beta","bolt",10]}]', expect=BAD_INPUT)
        cli("whatif", TINY, expect=BAD_INPUT)

    def test_levers_come_largest_first(self):
        savings = [r["savings"] for r in cli_json("sensitivity", SAMPLE)["negotiation_levers"]]
        self.assertEqual(savings, sorted(savings, reverse=True))
        self.assertGreater(savings[0], 0)

    def test_plan_carries_stock(self):
        plan = cli_json("plan", TINY_MULTIPERIOD)
        self.assertEqual(plan["tco"], 420)  # 40 units at 10, and 10 carried at 2
        self.assertEqual(plan["plan"][0]["end_inventory"], 10)

    def test_plan_needs_periods(self):
        self.assertIn("period", cli("plan", TINY, expect=BAD_INPUT).stderr)

    def test_validate_exits_1_on_an_error(self):
        self.assertEqual(cli_json("validate", TINY)["status"], "ok")
        bad = "part,supplier,demand,unit_cost,capacity,moq\nwidget,alpha,100,10,50,80\n"
        self.assertEqual(cli_json("validate", write(self, bad), expect=NO_AWARD)["status"], "error")

    def test_rules_show_what_the_file_implies(self):
        out = cli("rules", SAMPLE).stdout
        self.assertIn("13 landed", out)  # quoted 10, plus a 3 adjustment
        self.assertIn("one-off 2,000 if awarded", out)

    def test_rules_name_why_a_supplier_is_out(self):
        text = "part,supplier,demand,unit_cost,otif,min_otif\nABC,TI,100,10,85,90\nABC,CNS,100,12,95,\n"
        self.assertIn("EXCLUDED: on-time delivery is 85%", cli("rules", write(self, text)).stdout)

    def test_trace_ends_at_the_award(self):
        trace = cli_json("trace", SAMPLE)
        self.assertEqual(trace["tco"], 19534)
        self.assertEqual(sum(v["max"] for v in trace["phases"][-1]["vars"]), 250 + 220)
        self.assertIn("The award", cli("trace", SAMPLE).stdout)


class TestReport(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.out = os.path.join(folder.name, "award.html")

    def test_one_file_with_the_decision_in_it(self):
        cli("report", SAMPLE, "-o", self.out, "-s", "no cap: supplier=supplier2 global_share_cap=none")
        html = pathlib.Path(self.out).read_text(encoding="utf-8")
        for expected in ("19,534", "13,742", "sample.csv", "supplier3", "How the rules narrowed it down"):
            self.assertIn(expected, html)
        self.assertNotIn("<script src", html)

    def test_no_award_still_gets_a_document(self):
        cli("report", write(self, BLOCKED), "-o", self.out, expect=NO_AWARD)
        self.assertIn("raise a&#x27;s capacity on p to 7", pathlib.Path(self.out).read_text(encoding="utf-8"))

    def test_a_step_is_stated(self):
        cli("report", SAMPLE, "--increment", 5, "-o", self.out)
        self.assertIn("steps", pathlib.Path(self.out).read_text(encoding="utf-8"))

    def test_an_unwritable_path_is_an_error(self):
        cli("report", TINY, "-o", "/nonexistent/award.html", expect=BAD_INPUT)


class TestSetup(unittest.TestCase):
    def test_doctor(self):
        self.assertTrue(cli_json("doctor")["engine_works"])

    def test_sample_is_a_working_start(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "quotes.csv")
            cli("sample", path)
            self.assertEqual(cli_json("solve", path)["tco"], 19534)
            self.assertIn("already exists", cli("sample", path, expect=BAD_INPUT).stderr)

    def test_a_missing_swi_prolog_says_how_to_get_it(self):
        # In this process, because Windows gives a new one its own ProgramFiles.
        nowhere = dict.fromkeys(("PATH", "PROGRAMFILES", "PROGRAMFILES(X86)"), "/nonexistent")
        err = io.StringIO()
        with mock.patch.dict(os.environ, {**nowhere, "P2CLPFD_SWIPL": ""}), contextlib.redirect_stderr(err):
            self.assertEqual(main(["solve", TINY]), BAD_INPUT)
        self.assertIn("brew install swi-prolog", err.getvalue())

    def test_a_named_swi_prolog_is_used(self):
        env = {"PATH": "/nonexistent", "P2CLPFD_SWIPL": find_swipl()}
        self.assertEqual(cli_json("solve", TINY, env=env)["tco"], 367)

    def test_a_missing_file_is_bad_input(self):
        self.assertIn("nope.csv", cli("solve", "/nonexistent/nope.csv", expect=BAD_INPUT).stderr)


if __name__ == "__main__":
    unittest.main()
