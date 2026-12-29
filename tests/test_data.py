"""Reading files and applying what-ifs: nothing is guessed, nothing dropped."""

import json
import os
import tempfile
import unittest
import zipfile

from p2clpfd import DataError, Solver, SolveTimeout
from p2clpfd.report import award_csv
from p2clpfd.text import fix
from tests.helpers import MCU_EVENT, SAMPLE, TINY, write

HEAD = "part,supplier,demand,unit_cost"


class SolverCase(unittest.TestCase):
    def setUp(self):
        self.solver = Solver()
        self.addCleanup(self.solver.close)

    def tco(self, text, **kwargs):
        self.solver.load_text(text)
        award = self.solver.solve(**kwargs)
        return award and award["tco"]

    def rejects(self, text, *said):
        with self.assertRaises(DataError) as caught:
            self.solver.load_text(text)
        for words in said:
            self.assertIn(words, str(caught.exception))


class TestReading(SolverCase):
    def test_what_excel_writes(self):
        self.assertEqual(self.tco("\ufeffPart,Supplier,Demand,Unit Cost\r\nABC,TI,\"1,000\",$4.20\r\n"), 4200)
        self.assertEqual(self.tco("part;supplier;demand;unit_cost\nABC;TI;1000;4,20\n"), 4200)
        self.assertEqual(self.tco("part\tsupplier\tdemand\tunit_cost\nABC\tTI\t1000\t4.20\n"), 4200)

    def test_a_sheet_as_buyers_keep_it(self):
        text = (
            "RFQ 2027-014 Castings,,,,,,\nIssued 3 March,,,,,,\n,,,,,,\n"
            "Part Number,Description,Annual Volume,Vendor,Unit Price (EUR),Lead Time (days),Comments\n"
            "004-1,Bracket,800,Hübner,10.50,30,\n004-1,Bracket,800,Kovo,no bid,,on holiday\n"
            "004-1,Bracket,800,Tata,9.25,45,ok\nTOTAL,,800,,,,\nPrices valid 30 days,,,,,,\n"
        )
        self.assertEqual(self.tco(text), 7400)
        report = self.solver.validate()
        self.assertEqual(report["status"], "ok")
        said = " ".join(i["message"] for i in report["issues"])
        for words in ("no bid", "'TOTAL'", "'Prices valid 30 days'", "'Comments'"):
            self.assertIn(words, said)

    def test_a_price_per_hundred_is_not_taken_for_a_unit_price(self):
        self.solver.load_text("part,supplier,demand,Price (per 100)\na,x,100,500\n")
        self.assertIsNone(self.solver.solve())

    def test_a_quote_without_a_supplier_is_still_an_error(self):
        self.rejects(f"{HEAD}\nABC,,10,4\nABC,TI,10,4\n", "supplier is missing")

    def test_currencies_do_not_add_up(self):
        self.rejects(f"{HEAD}\na,x,5,$4\na,y,5,€4\n", "currencies")
        self.rejects(f"{HEAD},Currency\na,x,5,4,EUR\na,y,5,4,USD\n", "EUR", "USD")
        self.assertEqual(self.tco(f"{HEAD},Currency\na,x,5,€4,EUR\n"), 20)

    def test_a_column_per_supplier(self):
        text = (
            "Bid tab 14,,,,,,,\nPart No,Annual Volume,Target Price,TI Price,CNS,Infineon - Unit Price,TI MOQ,Comments\n"
            "A-1,1000,3.9,4.2,4.0,no bid,500,ok\nA-2,500,2,2.2,,2.1,,\nA-3,10,2,,,,,\nTOTAL,1510,,6,4,2,,\n"
        )
        self.assertEqual(self.tco(text), 5050)
        self.assertEqual([q.get("moq") for q in self.solver.rules()["parts"][0]["quotes"] if q["supplier"] == "TI"], [500])
        said = self.issue("supplier_columns")
        self.assertIn("suppliers: TI, CNS, Infineon.", said)
        self.assertIn("not: Target Price", said)
        self.assertIn("A-3", " ".join(self.solver.data_warnings()))

    def test_one_supplier_column_is_not_enough_to_guess_from(self):
        self.rejects("part,demand,TI\na,5,4\n", "one row per quote")

    def issue(self, kind):
        return " ".join(i["message"] for i in self.solver.validate()["issues"] if i["kind"] == kind)

    def test_one_supplier_under_two_names(self):
        self.tco(f"{HEAD}\na,Kovo a.s.,5,4\nb,KOVO as,5,4\nb,Hübner GmbH,5,5\na,Huebner,5,5\n")
        self.assertIn("KOVO as and Kovo a.s.", self.issue("same_name"))
        self.tco(f"{HEAD}\na,Fonderie Rhone,5,4\nb,Fonderie Rhône SA,5,4\n")
        self.assertIn("Rhône", self.issue("same_name"))
        self.tco(f"{HEAD}\na,supplier1,5,4\na,supplier2,5,5\nb,supplier1,5,4\n")
        self.assertEqual(self.issue("same_name"), "")

    def test_a_price_far_from_the_others(self):
        self.tco(f"{HEAD}\na,x,5,430\na,y,5,4.1\na,z,5,4.4\nb,x,5,1\nb,y,5,3\n")
        self.assertIn("x quotes a at 430", self.issue("price_outlier"))
        self.assertIn("per 100 units", self.issue("price_outlier"))
        self.assertNotIn("quotes b", self.issue("price_outlier"))

    def test_a_remark_that_changes_the_price(self):
        self.tco(f"{HEAD},Comments\na,x,5,4,price per 100 pcs\na,y,5,4,valid until May\n")
        self.assertIn("x on a", self.issue("price_basis"))
        self.assertIn("'valid until May'", self.issue("remarks"))
        self.tco("Item No,Annual Qty,A Corp,B Corp,Remarks\np,5,4,5,B is per 100 pcs\n")
        self.assertIn("Line 2 (p) has", self.issue("price_basis"))

    def test_a_rule_for_every_part_of_a_kind(self):
        text = (f"{HEAD},Description\na,x,10,4,Valve body\na,y,10,5,valve  body\nb,x,10,4,Shaft\nb,y,10,5,Shaft\n"
                "c,y,10,5,Shaft\n")
        self.tco(text)
        self.solver.correct([{"where": {"description": "Valve Body"}, "min_suppliers": 2, "min_award_pct": 30},
                             {"supplier": "x", "where": {"Description": "Shaft"}, "exclude": True}])
        self.assertEqual(self.solver.solve()["tco"], 7 * 4 + 3 * 5 + 50 + 50)
        self.assertEqual(self.solver.solve(changes={"part": ["b", "c"], "demand": 20})["tco"], 43 + 200)
        for change, said in (({"where": {"Descripton": "Shaft"}, "exclude": True}, "Did you mean description"),
                             ({"where": {"Description": "Shafts"}, "exclude": True}, "Did you mean Shaft"),
                             ({"where": "Shaft", "exclude": True}, "where must name")):
            with self.subTest(change=change), self.assertRaisesRegex(DataError, said):
                self.solver.correct(change)

    def test_corrections_become_the_event(self):
        self.tco(f"{HEAD}\na,TI,5,4\nb,TI Inc,5,4\nb,CNS,5,6\na,CNS,5,6\n")
        self.solver.correct([{"supplier": "TI Inc", "rename": "TI"}, {"global_share_cap": 60}])
        self.assertEqual(self.solver.solve()["tco"], 6 * 4 + 4 * 6)
        self.assertEqual(self.issue("same_name"), "")
        with self.assertRaisesRegex(DataError, "both have a quote for a"):
            self.solver.correct({"supplier": "CNS", "rename": "TI"})
        with self.assertRaisesRegex(DataError, "not a rename"):
            self.solver.correct({"supplier": "CNS", "part": "a", "rename": "X"})

    def test_money_is_exact(self):
        self.assertEqual(self.tco(f"{HEAD}\na,x,3,0.1\nb,x,3,0.2\n"), 0.9)

    def test_leading_zeros_survive(self):
        self.solver.load_text(f"{HEAD}\n00123,007,5,1\n")
        award = self.solver.solve()["allocations"][0]
        self.assertEqual((award["part"], award["suppliers"][0]["supplier"]), ("00123", "007"))

    def test_names_can_hold_anything(self):
        self.solver.load_text(f"{HEAD}\n\"5\"\" pipe, O'Neil\",Müller & Söhne,5,1\n")
        self.assertEqual(self.solver.solve()["allocations"][0]["suppliers"][0]["supplier"], "Müller & Söhne")

    def test_price_breaks_both_ways(self):
        rows = f"{HEAD},tier_from\np,a,100,5,1\np,a,100,4,50\np,b,100,4.5,1\n"
        cell = "part,supplier,demand,unit_cost,price_breaks\np,a,100,,1:5; 50:4\np,b,100,4.5,\n"
        self.assertEqual(self.tco(rows), 400)
        self.assertEqual(self.tco(cell), 400)

    def test_zero_and_no_mean_no(self):
        for flag in ("0", "no", "false", ""):
            text = f"{HEAD},dual_source\np,a,10,1,{flag}\np,b,10,2,\n"
            self.assertEqual(self.tco(text), 10, flag)
        self.assertEqual(self.tco(f"{HEAD},dual_source\np,a,10,1,yes\np,b,10,2,\n"), 11)

    def test_errors_name_the_cell(self):
        self.rejects(f"{HEAD}\nABC,TI,lots,4\n", "line 2", "demand", "lots")
        self.rejects(f"{HEAD}\nABC,TI,3.5,4\n", "whole")
        self.rejects("item,vendor2,qty\nABC,TI,100\n", "supplier")
        self.rejects(f"{HEAD},share_max\nABC,TI,10,4,140\n", "share_max")

    def test_contradictions_are_not_settled_by_the_last_row(self):
        self.rejects(f"{HEAD}\nABC,TI,10,4\nABC,CNS,20,4\n", "ABC", "demand")

    def test_half_a_rule_is_not_ignored(self):
        self.rejects(f"{HEAD},rebate_pct\nABC,TI,10,4,5\n", "rebate_threshold")

    def test_a_column_it_does_not_know_is_reported(self):
        self.solver.load_text(f"{HEAD},capcity\nABC,TI,10,4,5\n")
        messages = " ".join(i["message"] for i in self.solver.validate()["issues"])
        self.assertIn("capcity", messages)
        self.assertIn("capacity", messages)

    def test_json_and_rows(self):
        rows = [{"part": "p", "supplier": "a", "demand": 10, "unit_cost": 1.5}]
        self.solver.load(write(self, json.dumps(rows), ".json"))
        self.assertEqual(self.solver.solve()["tco"], 15)
        self.solver.load_rows(rows)
        self.assertEqual(self.solver.solve()["tco"], 15)

    def test_xlsx(self):
        text = '<c r="{r}" t="inlineStr"><is><t>{v}</t></is></c>'
        plain = '<c r="{r}"><v>{v}</v></c>'
        rows = [["part", "supplier", "demand", "unit_cost"], ["00123", "TI", 10, 4.25]]
        body = ""
        for y, row in enumerate(rows, 1):
            cells = "".join(
                (text if isinstance(v, str) else plain).format(r=f"{'ABCD'[x]}{y}", v=v) for x, v in enumerate(row)
            )
            body += f'<row r="{y}">{cells}</row>'
        main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
        rel = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "quotes.xlsx")
            with zipfile.ZipFile(path, "w") as book:
                book.writestr("xl/workbook.xml", f'<workbook xmlns="{main}" xmlns:r="{rel}"><sheets>'
                              '<sheet name="Quotes" sheetId="1" r:id="rId1"/>'
                              '<sheet name="Rules" sheetId="2" r:id="rId2"/></sheets></workbook>')
                book.writestr("xl/_rels/workbook.xml.rels",
                              '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                              f'<Relationship Id="rId1" Type="{rel}/worksheet" Target="worksheets/sheet1.xml"/>'
                              f'<Relationship Id="rId2" Type="{rel}/worksheet" Target="worksheets/sheet2.xml"/>'
                              '</Relationships>')
                book.writestr("xl/worksheets/sheet1.xml",
                              f'<worksheet xmlns="{main}"><sheetData>{body}</sheetData></worksheet>')
                rule = text.format(r="A1", v="Nobody above 40% of volume")
                book.writestr("xl/worksheets/sheet2.xml",
                              f'<worksheet xmlns="{main}"><sheetData><row r="1">{rule}</row></sheetData></worksheet>')
            self.solver.load(path)
            self.assertEqual(self.solver.solve()["tco"], 42.5)
            self.assertEqual(self.solver.solve()["allocations"][0]["part"], "00123")
            self.assertIn("Nobody above 40% of volume", self.solver.data_warnings()[0])
            self.solver.correct({"global_share_cap": 100})
            self.assertEqual(self.solver.data_warnings(), [])  # someone has read it
            with self.assertRaises(DataError):
                self.solver.load(path, sheet="Nope")


#: Rebates in two levels, limits on money, groups and a bundle.
MONEY = """\
part,supplier,demand,unit_cost,fixed_cost,spend_rebates,spend_share_cap,spend_cap,min_total_award,group,group_share_min,bundle,max_total_suppliers
valve,acme,1000,10,,20000:2; 40000:5,60,,,global,,,3
valve,borex,1000,10.5,,,,,,local,30,,
valve,corp,1000,9.8,500,,,15000,8000,global,,,
pump,acme,500,40,,,,,,,,,
pump,borex,500,41,,,,,,,,,
pump,corp,500,42,,,,,,,,,
seal,acme,4000,2,,,,,,,,,
seal,borex,4000,2.1,,,,,,,,,
seal,corp,4000,1.95,,,,,,,,,
valve,borex,1000,9.6,,,,,,,,both,
seal,borex,4000,1.95,,,,,,,,both,
"""


class TestMoneyRules(SolverCase):
    def setUp(self):
        super().setUp()
        self.solver.load_text(MONEY)

    def test_the_award_names_its_bundle_and_its_rebate(self):
        award = self.solver.solve()
        self.assertEqual((award["tco"], award["optimal"]), (37_000, True))
        won = {(a["part"], s["supplier"], s.get("bundle")) for a in award["allocations"] for s in a["suppliers"]}
        self.assertEqual(won, {("pump", "acme", None), ("seal", "borex", "both"), ("valve", "borex", "both")})
        rebate = award["rebates"][0]
        self.assertEqual((rebate["supplier"], rebate["basis"], rebate["threshold"], rebate["pct"], rebate["saving"]),
                         ("acme", "spend", 20_000, 2, 400))
        self.assertIn(",bundle\n", award_csv(award))

    def test_what_ifs_on_the_new_rules(self):
        for change, tco in (
            ("supplier=borex bundle=both exclude", None),
            ("supplier=borex bundle=both unit_cost=-10%", 35_260),
            ("supplier=acme spend_rebates=none", 37_400),
            ("supplier=acme spend_rebates='20000:10'", 35_400),
        ):
            with self.subTest(change=change):
                award = self.solver.solve(changes=change)
                self.assertEqual(self.solver.solve()["tco"], 37_000)
                if tco is not None:
                    self.assertEqual(award["tco"], tco)
                else:
                    self.assertGreater(award["tco"], 37_000)

    def test_a_group_and_its_share(self):
        self.assertGreater(self.solver.solve(changes={"group": "local", "group_share_min": 70})["tco"], 37_000)
        with self.assertRaisesRegex(DataError, "no supplier is in a group"):
            self.solver.solve(changes={"group": "loca", "group_share_min": 70})

    def test_mistakes(self):
        for text, said in (
            (MONEY.replace("borex,1000,9.6", "borex,1000,"), "bundle"),
            (MONEY.replace("20000:2; 40000:5", "20000"), "spend_rebates"),
            (MONEY.replace("pump,acme,500,40,,,,,,", "pump,acme,500,40,,,50,,,"), "spend_share_cap"),
        ):
            with self.subTest(said=said), self.assertRaisesRegex(DataError, said):
                self.solver.load_text(text)

    def test_the_way_out_of_a_spend_limit_is_named(self):
        self.solver.correct([{"group": "local", "group_share_min": None}, {"supplier": "borex", "exclude": True},
                             {"spend_share_cap": None}, {"supplier": "acme", "spend_cap": 20_000}])
        found = self.solver.diagnose()
        self.assertEqual(found["status"], "portfolio_blocked")
        self.assertIn("spend_cap", {f["constraint"] for f in found["fixes"]})
        for one in found["fixes"]:
            self.assertNotIn("_", fix(one))


class TestChanges(SolverCase):
    def compare(self, *changes):
        report = self.solver.compare_scenarios([{"name": str(i), "changes": c} for i, c in enumerate(changes)])
        return [r["tco"] for r in report["results"]]

    def test_the_words_of_the_file(self):
        self.solver.load_text(MCU_EVENT)
        self.assertEqual(self.compare(
            [],
            [{"part": "ABC", "supplier": "ti", "share_min": 70, "share_max": 70},
             {"part": "ABC", "supplier": "infineon", "share_min": 30, "share_max": 30}],
            "supplier=CNS unit_cost=+10%",
            {"part": "ABC", "demand": "-50%"},
            "supplier=cns exclude",
        ), [87_200_000, 92_300_000, 88_800_000, 43_600_000, 89_000_011])

    def test_the_older_form_means_the_same(self):
        self.solver.load_text(MCU_EVENT)
        self.assertEqual(self.compare(
            [],
            [{"set": "share(ABC,ti,70,70)"}, {"set": "share(ABC,infineon,30,30)"}],
            [{"cost_delta": ["CNS", "ABC", 10]}],
            [{"demand_delta": ["ABC", -50]}],
        ), [87_200_000, 92_300_000, 88_800_000, 43_600_000])

    def test_a_what_if_leaves_the_event_alone(self):
        self.solver.load(SAMPLE)
        for _ in range(2):
            self.solver.solve(changes=["supplier=supplier2 unit_cost=1", "supplier=supplier2 unit_cost=2"])
            self.assertEqual(self.solver.solve()["tco"], 19534)

    def test_a_change_that_changes_nothing_says_so(self):
        self.solver.load(TINY)
        report = self.solver.compare_scenarios([{"name": "a", "changes": []},
                                                {"name": "b", "changes": "supplier=alpha part=bolt capacity=12"}])
        self.assertIn("note", report["results"][1])

    def test_mistakes(self):
        self.solver.load(TINY)
        for change in ("supplier=nobody unit_cost=5", "supplier=alpha colour=red", {"cost_delta": ["zed", "bolt", 5]},
                       {"set": "share(bolt,alpha,70"}, "part=bolt demand=none", {"supplier": "alpha"}):
            with self.subTest(change=change), self.assertRaises(DataError):
                self.solver.solve(changes=change)


class TestEngine(SolverCase):
    def test_a_time_limit_is_kept_and_the_gap_is_honest(self):
        # Many parts under one tight cap: too hard to prove in a blink.
        rows = [
            {"part": f"p{p}", "supplier": f"s{s}", "demand": 997 + p, "unit_cost": 50 + (p * 7 + s * 13) % 29,
             "fixed_cost": 900 + 37 * s, "moq": 150, "global_share_cap": 23}
            for p in range(60) for s in range(8)
        ]
        self.solver.load_rows(rows)
        try:
            award = self.solver.solve(time_limit=0.3)
        except SolveTimeout:
            return
        self.assertLess(award["seconds"], 3)
        if not award["optimal"]:
            self.assertLessEqual(award["lower_bound"], award["tco"])

    def test_closing_and_asking_again(self):
        self.solver.load(TINY)
        self.solver.close()
        self.assertEqual(self.solver.solve()["tco"], 367)

    def test_an_engine_that_died_comes_back(self):
        self.solver.load(TINY)
        self.solver.solve()
        self.solver._engine._proc.kill()
        self.solver._engine._proc.wait()
        self.assertEqual(self.solver.solve()["tco"], 367)


if __name__ == "__main__":
    unittest.main()
