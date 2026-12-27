"""The MCP server: both protocol generations, and every tool."""

import json
import os
import subprocess
import sys
import tempfile
import unittest

from p2clpfd import mcp
from p2clpfd.model import COLUMNS
from tests.helpers import BLOCKED, REPO, SAMPLE, TINY, TINY_MULTIPERIOD

VERSION_KEY = "io.modelcontextprotocol/protocolVersion"


def request(method, params=None, version=None, id=1):
    params = dict(params or {})
    if version:
        params["_meta"] = {VERSION_KEY: version}
    return {"jsonrpc": "2.0", "id": id, "method": method, "params": params}


def call(name, **arguments):
    """One tool call, straight to the handler."""
    return mcp.handle(request("tools/call", {"name": name, "arguments": arguments}))["result"]


def answer(name, **arguments):
    result = call(name, **arguments)
    assert not result["isError"], result
    assert json.loads(result["content"][0]["text"]) == result["structuredContent"]
    return result["structuredContent"]


class TestProtocol(unittest.TestCase):
    def test_over_a_real_pipe(self):
        lines = [
            json.dumps(request("initialize", {"protocolVersion": "2025-06-18"})),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            "{not json",
            json.dumps(request("tools/call", {"name": "solve_allocation", "arguments": {"file": TINY}}, id=2)),
        ]
        proc = subprocess.run([sys.executable, "-m", "p2clpfd", "mcp"], input="\n".join(lines) + "\n",
                              capture_output=True, text=True, cwd=REPO, timeout=60)
        first, broken, solved = map(json.loads, proc.stdout.splitlines())
        self.assertEqual(first["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(broken["error"]["code"], -32700)
        self.assertEqual(solved["result"]["structuredContent"]["tco"], 367)
        self.assertEqual(proc.returncode, 0)

    def test_initialize_offers_the_newest_version_it_shares(self):
        result = mcp.handle(request("initialize", {"protocolVersion": "1999-01-01"}))["result"]
        self.assertEqual(result["protocolVersion"], "2025-11-25")

    def test_discover(self):
        result = mcp.handle(request("server/discover", version=mcp.MODERN))["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertIn(mcp.MODERN, result["supportedVersions"])
        self.assertIn("ttlMs", result)
        self.assertEqual(result["cacheScope"], "public")

    def test_modern_results_carry_what_the_spec_requires(self):
        listed = mcp.handle(request("tools/list", version=mcp.MODERN))["result"]
        self.assertEqual((listed["resultType"], listed["cacheScope"]), ("complete", "public"))
        called = mcp.handle(request("tools/call", {"name": "validate_data", "arguments": {"file": TINY}},
                                    version=mcp.MODERN))["result"]
        self.assertEqual(called["resultType"], "complete")
        self.assertNotIn("ttlMs", called)

    def test_an_unknown_version_lists_the_known_ones(self):
        error = mcp.handle(request("tools/list", version="2099-01-01"))["error"]
        self.assertEqual(error["code"], -32022)
        self.assertIn(mcp.MODERN, error["data"]["supported"])

    def test_errors(self):
        self.assertEqual(mcp.handle(request("nope"))["error"]["code"], -32601)
        self.assertEqual(mcp.handle(request("tools/call", {"name": "nope"}))["error"]["code"], -32602)
        self.assertEqual(mcp.handle(request("resources/read", {"uri": "x"}))["error"]["code"], -32602)
        self.assertEqual(mcp.handle([])["error"]["code"], -32600)
        self.assertIsNone(mcp.handle({"jsonrpc": "2.0", "method": "notifications/cancelled"}))

    def test_tools_are_described_and_all_implemented(self):
        self.assertEqual({t["name"] for t in mcp.TOOLS}, set(mcp._HANDLERS))
        for tool in mcp.TOOLS:
            self.assertGreater(len(tool["description"]), 60, tool["name"])
            self.assertLessEqual(set(tool["inputSchema"]["required"]), set(tool["inputSchema"]["properties"]))
            self.assertEqual(tool["annotations"]["readOnlyHint"], not tool["name"].startswith("write_"))

    def test_the_column_reference_covers_every_column(self):
        text = mcp.handle(request("resources/read", {"uri": mcp.SCHEMA_URI}))["result"]["contents"][0]["text"]
        for name in COLUMNS:
            self.assertIn(f"| {name} |", text)


class TestTools(unittest.TestCase):
    def test_get_advice(self):
        advice = answer("get_advice", file=SAMPLE)
        self.assertEqual((advice["status"], advice["tco"]), ("ok", 19534))
        self.assertTrue(all(f["say_to_user"] for f in advice["findings"]))
        self.assertEqual(sum(s["spend"] for s in advice["spend_by_supplier"]), 19534)

    def test_get_advice_when_nothing_is_possible(self):
        advice = answer("get_advice", csv_text=BLOCKED)
        self.assertEqual(advice["status"], "infeasible")
        self.assertIn("capacity on p to 7", advice["findings"][0]["say_to_user"])

    def test_solve_from_rows(self):
        rows = [{"part": "p", "supplier": "a", "demand": 10, "unit_cost": 4.2, "capacity": 6},
                {"part": "p", "supplier": "b", "demand": 10, "unit_cost": 5}]
        award = answer("solve_allocation", rows=rows)
        self.assertAlmostEqual(award["tco"], 45.2)
        self.assertTrue(award["optimal"])
        changed = answer("solve_allocation", rows=rows, changes=[{"supplier": "a", "capacity": None}])
        self.assertAlmostEqual(changed["tco"], 42)

    def test_solve_can_list_some_parts(self):
        award = answer("solve_allocation", file=SAMPLE, parts=["part2"])
        self.assertEqual([a["part"] for a in award["allocations"]], ["part2"])
        self.assertEqual(award["tco"], 19534)
        self.assertTrue(call("solve_allocation", file=SAMPLE, parts=["part9"])["isError"])

    def test_solve_says_when_the_budget_is_the_problem(self):
        self.assertEqual(answer("solve_allocation", file=SAMPLE, max_cost=1)["cheapest_tco"], 19534)
        self.assertEqual(answer("solve_allocation", csv_text=BLOCKED, max_cost=1)["status"], "infeasible")

    def test_explain_supplier(self):
        reply = answer("explain_supplier", file=SAMPLE, supplier="supplier1", part="part1", share_pct=20)
        self.assertEqual(reply["extra_cost"], 4750)
        self.assertIn("4,750 more", reply["say_to_user"])

    def test_targets_levers_scenarios(self):
        self.assertEqual(answer("price_targets", file=SAMPLE)["targets"][0]["winning_quote"], 65)
        self.assertEqual(answer("analyze_sensitivity", file=SAMPLE)["negotiation_levers"][0]["savings"], 736)
        report = answer("compare_scenarios", file=SAMPLE,
                        scenarios=[{"name": "dearer", "changes": [{"supplier": "supplier2", "unit_cost": "+10%"}]}])
        self.assertEqual(report["deltas"], [{"name": "dearer", "delta": 264, "pct": 1.35}])
        self.assertNotIn("allocations", report["results"][0])

    def test_diagnose_reads_as_sentences(self):
        fixes = answer("diagnose", csv_text=BLOCKED)["parts"][0]["fixes"]
        self.assertEqual(fixes[0]["say_to_user"], "raise a's capacity on p to 7 (now 4)")
        self.assertEqual(answer("diagnose", file=TINY)["status"], "feasible")

    def test_diagnose_says_when_exceptions_for_parts_are_not_enough(self):
        # Slow is out, so q has nobody, and a alone cannot carry p, r and s at 50%.
        rows = [{"part": p, "supplier": s, "demand": 10, "unit_cost": 5, "lead_time": 60 if s == "slow" else 10}
                for p in "pqrs" for s in ("fast", "slow") if (p, s) != ("q", "fast")]
        rules = [{"global_share_cap": 50}, {"max_lead_time": 30}]
        report = answer("diagnose", rows=rows, corrections=rules)
        self.assertEqual([p["part"] for p in report["parts"]], ["q"])
        self.assertIn("raise the share cap on fast to 75% (now 50%)",
                      [f["say_to_user"] for f in report["across_parts_too"]])
        self.assertIn("not enough", report["say_to_user"])
        partly = [*rules, {"part": "q", "max_lead_time": None}]
        self.assertEqual(answer("diagnose", rows=rows, corrections=partly)["status"], "portfolio_blocked")
        done = [{"global_share_cap": 75}, *partly[1:]]
        self.assertEqual(answer("diagnose", rows=rows, corrections=done)["status"], "feasible")
        # With a looser cap from the start, an exception for q is all it takes.
        self.assertNotIn("across_parts_too", answer("diagnose", rows=rows, corrections=done[:2]))

    def test_a_saved_award_says_what_comes_back_as_rebate(self):
        rows = [{"part": "p", "supplier": "a", "demand": 10, "unit_cost": 5, "spend_rebates": "40:10"}]
        with tempfile.TemporaryDirectory() as folder:
            reply = answer("write_award", rows=rows, output_path=os.path.join(folder, "award.csv"))
        self.assertEqual(reply["tco"], 45)
        self.assertIn("add up to 50. Rebates of 5 ", reply["before_rebates"])

    def test_exceptions_are_listed_priced_and_can_be_saved(self):
        rows = [{"part": p, "supplier": s, "demand": 10, "unit_cost": c, "lead_time": d} for p, s, c, d in (
            ("p", "fast", 9, 10), ("p", "slow", 5, 60), ("q", "slow", 5, 60), ("r", "fast", 6, 10), ("r", "slow", 5, 60))]
        asked = {"rows": rows, "corrections": [{"max_lead_time": 30}]}
        report = answer("find_exceptions", **asked, rules=["max_lead_time"])
        self.assertEqual(report["fewest_possible"], 1)
        self.assertEqual([(o["exceptions"], o["tco"]) for o in report["options"]], [(1, 200), (2, 160), (3, 150)])
        self.assertEqual(report["options"][0]["where"], ["q from slow, 10 units: lead time 60 days, limit 30 days"])
        self.assertIn("with at most 1 exception.", report["options"][0]["proof"])
        self.assertNotIn("allocations", report["options"][0])
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "award.csv")
            saved = answer("write_award", **asked, exceptions={"rules": ["max_lead_time"], "count": 2}, output_path=path)
            self.assertEqual((saved["tco"], len(saved["exceptions"])), (160, 2))
            with open(path, encoding="utf-8") as f:
                self.assertIn("p,slow,10,5,50,0", f.read())
            short = answer("write_award", **asked, exceptions={"rules": ["max_lead_time"], "count": 0},
                           output_path=os.path.join(folder, "none.csv"))
            self.assertEqual(short["status"], "infeasible")
        self.assertTrue(call("find_exceptions", **asked, rules=["global_share_cap"])["isError"])

    def test_the_saved_exceptions_are_the_ones_asked_for_when_none_is_needed(self):
        rows = [{"part": "p", "supplier": s, "demand": 10, "unit_cost": c, "min_suppliers": 2, "min_award_pct": 30}
                for s, c in (("a", 5), ("b", 9))]
        with tempfile.TemporaryDirectory() as folder:
            saved = answer("write_award", rows=rows, exceptions={"rules": ["min_suppliers"], "count": 1},
                           output_path=os.path.join(folder, "award.csv"))
        self.assertEqual((saved["tco"], len(saved["exceptions"])), (50, 1))

    def test_quotes_a_correction_took_out_are_named(self):
        text = "part,supplier,demand,unit_cost,Family\np,a,10,5,Shaft\np,b,10,6,Shaft\n"
        bar = {"supplier": "a", "where": {"Family": "Shaft"}, "exclude": True}
        self.assertEqual(answer("read_rules", csv_text=text, corrections=[bar])["excluded_by_corrections"], [bar])
        self.assertNotIn("excluded_by_corrections", answer("read_rules", csv_text=text))
        self.assertIn("pick parts by it, with where", json.dumps(answer("validate_data", csv_text=text)))

    def test_exceptions_can_be_counted_by_part(self):
        # p needs two suppliers and only late ones quote: two exceptions, on one part.
        rows = [{"part": "p", "supplier": s, "demand": 10, "unit_cost": c, "min_suppliers": 2, "lead_time": 60}
                for s, c in (("a", 5), ("b", 6))]
        rows += [{"part": "q", "supplier": s, "demand": 10, "unit_cost": c, "lead_time": d}
                 for s, c, d in (("a", 5, 60), ("c", 9, 10))]
        asked = {"rows": rows, "corrections": [{"max_lead_time": 30}]}
        by_award = answer("find_exceptions", **asked, rules=["max_lead_time"])
        by_part = answer("find_exceptions", **asked, rules=["max_lead_time"], per="part")
        self.assertEqual((by_award["fewest_possible"], by_part["fewest_possible"]), (2, 1))
        self.assertIn("per set to part", by_award["counting"])
        self.assertIn("At least 1 part needs", by_part["say_to_user"])
        self.assertEqual(len(by_part["options"][0]["where"]), 2)
        self.assertIn("with exceptions on at most 1 part", by_part["options"][0]["proof"])
        with tempfile.TemporaryDirectory() as folder:
            def save(name, **per):
                return answer("write_award", **asked, exceptions={"rules": ["max_lead_time"], "count": 1, **per},
                              output_path=os.path.join(folder, name))
            self.assertEqual(save("award.csv")["status"], "infeasible")
            saved = save("part.csv", per="part")
        self.assertEqual((saved["status"], saved["tco"]), ("ok", by_part["options"][0]["tco"]))

    def test_the_rest_answer(self):
        self.assertEqual(answer("validate_data", file=TINY)["status"], "ok")
        self.assertEqual(len(answer("read_rules", file=SAMPLE)["parts"]), 2)
        self.assertEqual(answer("solve_multiperiod", file=TINY_MULTIPERIOD)["tco"], 420)
        trace = answer("solve_trace", file=SAMPLE, parts=["part1"])
        self.assertEqual({v["part"] for p in trace["phases"] for v in p["vars"]}, {"part1"})

    def test_corrections_and_warnings_travel_with_every_answer(self):
        text = "part,supplier,demand,unit_cost\na,Acme GmbH,10,4\nb,ACME,10,4\na,Zed,10,5\nb,Zed,10,500\n"
        raw = answer("solve_allocation", csv_text=text)
        self.assertEqual(len(raw["data_warnings"]), 2)
        self.assertIn("as it was read", answer("get_advice", csv_text=text)["proof"])
        fixes = [{"supplier": "Acme GmbH", "rename": "ACME"}, {"supplier": "Zed", "part": "b", "unit_cost": 5},
                 {"global_share_cap": 60}]
        fixed = answer("solve_allocation", csv_text=text, corrections=fixes)
        self.assertEqual(fixed["tco"], 12 * 4 + 8 * 5)
        self.assertNotIn("data_warnings", fixed)
        self.assertEqual(answer("get_advice", csv_text=text, corrections=fixes)["tco"], 88)
        self.assertTrue(call("get_advice", csv_text=text, corrections=[{"supplier": "Nope", "rename": "x"}])["isError"])

    def test_what_if_says_what_not_reacting_costs(self):
        rows = [{"part": "p", "supplier": "a", "demand": 10, "unit_cost": 4},
                {"part": "p", "supplier": "b", "demand": 10, "unit_cost": 5}]
        report = answer("compare_scenarios", rows=rows, scenarios=[
            {"name": "a +50%", "changes": [{"supplier": "a", "unit_cost": "+50%"}]},
            {"name": "no a", "changes": [{"supplier": "a", "exclude": True}]},
            {"name": "nobody", "changes": [{"supplier": "a", "capacity": 1}, {"supplier": "b", "capacity": 1}]}])
        _, dearer, without, nobody = report["results"]
        self.assertEqual((dearer["tco"], dearer["kept_award_tco"]), (50, 60))
        self.assertEqual((without["tco"], without["kept_award_tco"]), (50, None))
        self.assertIn("diagnose", nobody["next"])
        self.assertIn("p cannot be sourced under its own rules", nobody["say_to_user"])
        self.assertNotIn("across parts", nobody["say_to_user"])
        self.assertEqual(dearer["moved"], {"parts": 1, "largest": [{"part": "p", "units": {"a": -10, "b": 10}}]})
        self.assertEqual(dearer["suppliers"][0], {"supplier": "b", "units": 10, "units_pct": 100, "spend": 50,
                                                  "spend_pct": 100})

    def test_a_long_award_says_it_is_cut_and_can_be_saved_whole(self):
        rows = [{"part": f"p{i}", "supplier": s, "demand": 10, "unit_cost": c} for i in range(50)
                for s, c in (("=a", 1), ("b", 2))]
        cut = answer("solve_allocation", rows=rows)
        self.assertEqual((next(iter(cut)), len(cut["allocations"]), cut["parts_not_listed"]), ("incomplete", 40, 10))
        whole = answer("solve_allocation", rows=rows, parts=[r["part"] for r in rows[::2]])
        self.assertEqual(len(whole["allocations"]), 50)
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "award.csv")
            self.assertEqual(answer("write_award", rows=rows, output_path=path)["lines"], 50)
            with open(path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
            self.assertEqual((len(lines), lines[1]), (51, "p0,'=a,10,1,10,0"))
            self.assertTrue(call("write_award", rows=rows, output_path=path)["isError"])
            answer("write_award", rows=rows, output_path=path, overwrite=True)
            theirs = os.path.join(folder, "quotes.csv")
            with open(theirs, "w", encoding="utf-8") as fh:
                fh.write("part,supplier\n")
            self.assertTrue(call("write_award", rows=rows, output_path=theirs, overwrite=True)["isError"])

    def test_a_winning_price_that_is_a_rivals_quote_is_marked(self):
        rows = [{"part": "p", "supplier": "a", "demand": 10, "unit_cost": 4},
                {"part": "p", "supplier": "b", "demand": 10, "unit_cost": 5}]
        reply = answer("explain_supplier", rows=rows, supplier="b", part="p")
        self.assertEqual((reply["would_win_qty"], reply["would_win_at"]), (10, 3.99))
        self.assertEqual(reply["same_as_quote_of"], ["a"])

    def test_write_report_will_not_overwrite_unasked(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "award.html")
            self.assertEqual(answer("write_report", file=SAMPLE, output_path=path)["tco"], 19534)
            self.assertTrue(os.path.getsize(path) > 5000)
            self.assertIn("already exists", call("write_report", file=SAMPLE, output_path=path)["content"][0]["text"])
            answer("write_report", file=SAMPLE, output_path=path, overwrite=True)

    def test_mistakes_come_back_as_something_to_act_on(self):
        for arguments, said in (
            ({}, "exactly one of"),
            ({"file": TINY, "csv_text": BLOCKED}, "exactly one of"),
            ({"file": "/nope.csv"}, "nope.csv"),
            ({"file": TINY, "budget": 5}, "no argument 'budget'"),
            ({"csv_text": "a,b\n1,2\n"}, "part and supplier"),
        ):
            with self.subTest(arguments=arguments):
                result = call("solve_allocation", **arguments)
                self.assertTrue(result["isError"])
                self.assertIn(said, result["content"][0]["text"])

    def test_nothing_leaks_from_one_call_to_the_next(self):
        answer("solve_allocation", file=SAMPLE, increment_pct=25)
        self.assertEqual(answer("solve_allocation", file=SAMPLE)["tco"], 19534)
        call("solve_allocation", csv_text="broken")
        self.assertEqual(answer("solve_allocation", file=TINY)["tco"], 367)


if __name__ == "__main__":
    unittest.main()
