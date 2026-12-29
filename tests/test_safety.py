"""What a hostile file, a careless caller or a misled agent can and cannot do."""

import json
import os
import random
import tempfile
import unittest
import zipfile

from p2clpfd import DataError, EngineError, Solver, mcp, sheet
from p2clpfd.safety import FOLDERS, MOST_BYTES, REPORT_MARK, clean_name, printable

from .helpers import SAMPLE, cli, write

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
WORKBOOK = (f'<workbook xmlns="{MAIN}" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="S" sheetId="1" r:id="r1"/></sheets></workbook>')
RELS = ('<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>')


def row(*cells):
    return "<row>" + "".join(f'<c r="{r}" t="inlineStr"><is><t>{t}</t></is></c>' for r, t in cells) + "</row>"


HEAD = row(("A1", "part"), ("B1", "supplier"), ("C1", "demand"), ("D1", "unit_cost"))
GOOD = row(("A2", "p"), ("B2", "s"), ("C2", "10"), ("D2", "1"))


def quote(**changes):
    return {"part": "p", "supplier": "s", "demand": 10, "unit_cost": 1, **changes}


def call(tool, **arguments):
    answer = mcp.handle({"id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}})["result"]
    return answer["isError"], answer["content"][0]["text"]


class TestExcel(unittest.TestCase):
    def book(self, body, before=""):
        path = write(self, "", ".xlsx")
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("xl/workbook.xml", WORKBOOK)
            z.writestr("xl/_rels/workbook.xml.rels", RELS)
            with z.open("xl/worksheets/sheet1.xml", "w") as member:
                member.write(f'{before}<worksheet xmlns="{MAIN}"><sheetData>'.encode())
                for piece in [body] if isinstance(body, str) else body:
                    member.write(piece.encode())
                member.write(b"</sheetData></worksheet>")
        return path

    def test_the_book_used_here_is_readable(self):
        self.assertEqual(len(sheet.read(self.book(HEAD + GOOD)).rows), 1)

    def test_a_zip_bomb_is_refused(self):
        path = self.book([HEAD, *[" " * (1 << 20)] * ((MOST_BYTES >> 20) + 5)])
        self.assertLess(os.path.getsize(path), 1 << 20)
        with self.assertRaisesRegex(DataError, "unpacks to more than"):
            sheet.read(path)

    def test_a_cell_far_to_the_right_is_refused(self):
        with self.assertRaisesRegex(DataError, "past the last column"):
            sheet.read(self.book(HEAD + row(("ZZZZZZZ2", "x"))))

    def test_a_few_bytes_cannot_ask_for_a_billion_cells(self):
        with self.assertRaisesRegex(DataError, "more than 10,000,000 cells"):
            sheet.read(self.book(HEAD + row(("XFD2", "x")) * 700))

    def test_document_types_are_refused(self):
        for entity in ('"aaaa"', 'SYSTEM "file:///etc/passwd"'):
            path = self.book(HEAD + row(("A2", "&e;")), f"<!DOCTYPE x [<!ENTITY e {entity}>]>")
            with self.assertRaisesRegex(DataError, "document type"):
                sheet.read(path)

    def test_damaged_files_give_a_message_not_a_crash(self):
        with open(self.book(HEAD + GOOD), "rb") as fh:
            good = fh.read()
        rng = random.Random(3)
        for _ in range(500):
            bad = bytearray(good)
            for _ in range(rng.randint(1, 6)):
                bad[rng.randrange(len(bad))] = rng.randrange(256)
            path = write(self, "", ".xlsx")
            with open(path, "wb") as fh:
                fh.write(bad[: rng.randint(1, len(bad))] if rng.random() < 0.2 else bad)
            try:
                sheet.read(path)
            except DataError:
                pass


class TestNames(unittest.TestCase):
    def test_names_that_look_alike_are_alike(self):
        for name in ("Acme  GmbH", " Acme\nGmbH", "Acme\u00a0GmbH", "Ac\u200bme GmbH", "\ufeffAcme GmbH", "Acme \x1b\u202eGmbH",
                     "Acme \u200b GmbH", "Acme GmbH\u200d", "Acme GmbH\u3164", "Ac\u200cme GmbH", "Acme\ufe0f GmbH"):
            self.assertEqual(clean_name(name), "Acme GmbH", repr(name))
        self.assertEqual(clean_name("Mu\u0308ller"), "M\u00fcller")
        persian = "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"  # the joiner is part of the spelling
        self.assertEqual(clean_name(persian), persian)

    def test_a_name_copied_from_the_file_is_found(self):
        rows = [quote(part="ABC  1", supplier="b  c"), quote(part="ABC  1", supplier="d", unit_cost=5)]
        self.assertFalse(call("solve_allocation", rows=rows, parts=["ABC  1"])[0])
        self.assertIn('"part":"ABC 1"', call("solve_trace", rows=rows, parts=["ABC  1"])[1])
        with Solver(rows) as solver:
            self.assertEqual(solver.solve(changes={"remove": "cost('b  c',_,_)"})["tco"], 50)

    def test_a_disguised_supplier_does_not_escape_its_cap(self):
        rows = [quote(part=p, supplier=s, global_share_cap=50 if s == "Acme" else "", unit_cost=c)
                for p, s, c in (("p", "Acme", 1), ("q", "Acme\u200b", 1), ("p", "Borex", 9), ("q", "Borex", 9))]
        rows[1]["global_share_cap"] = 50
        with Solver(rows) as solver:
            self.assertEqual(solver.solve()["tco"], 10 * 1 + 10 * 9)

    def test_spellings_of_one_company_are_pointed_out(self):
        with Solver([quote(supplier="ACME Corp."), quote(supplier="Acme Corp")]) as solver:
            report = solver.validate()
        self.assertEqual(report["status"], "warning")
        self.assertIn("read as different suppliers", report["issues"][0]["message"])

    def test_placeholders_are_not_names(self):
        for name in ("*", "null", "true", "false", "\u200b", "x" * 301):
            with self.assertRaises(DataError, msg=name[:10]):
                Solver([quote(supplier=name)])
            with self.assertRaises(DataError, msg=name[:10]), Solver([quote()]) as solver:
                solver.solve(changes={"supplier": name, "part": "p", "unit_cost": 1})

    def test_the_terminal_is_not_driven_by_the_data(self):
        self.assertEqual(printable("a\x1b[2Jb\tc\n"), "a[2Jb\tc\n")
        proc = cli("solve", "-", stdin="part,\x1b]0;x\x07\np,a\n", expect=2)
        self.assertNotIn("\x1b", proc.stderr)


class TestEngine(unittest.TestCase):
    def test_time_limits_that_make_no_sense_are_refused(self):
        with Solver([quote()]) as solver:
            for limit in (0, -1, float("nan"), float("inf"), 1e9):
                with self.assertRaises(DataError):
                    solver.solve(time_limit=limit)
            self.assertEqual(solver.solve()["tco"], 10)

    def test_a_failed_request_never_leaves_its_answer_for_the_next(self):
        with Solver([quote()]) as solver:
            with self.assertRaises(OverflowError):
                solver._engine.ask("solve", 1e300)
            self.assertIn("parts", solver.rules())

    def test_an_answer_that_cannot_be_read_does_not_hang(self):
        with Solver([quote()]) as solver:
            solver.solve()
            solver._engine._proc.kill()
            solver._engine._proc.wait()
            self.assertEqual(solver.solve()["tco"], 10)
            answer = solver.compare_scenarios([{"name": "\ud800", "changes": []}], time_limit=1)
            self.assertEqual(answer["results"][0]["tco"], 10)

    def test_a_dead_engine_is_an_error_not_a_wait(self):
        with Solver([quote()]) as solver:
            solver.solve()
            solver._engine._lines.put(None)
            with self.assertRaises(EngineError):
                solver.solve()
            self.assertEqual(solver.solve()["tco"], 10)

    def test_the_checksum_is_of_what_was_read(self):
        path = write(self, "part,supplier,demand,unit_cost\np,a,10,1\n")
        with Solver(path) as solver:
            first = solver.source["sha256"]
            with open(path, "a", encoding="utf-8") as fh:
                fh.write("p,b,10,2\n")
            from p2clpfd import report
            self.assertEqual(report.build(solver, path)["source"]["sha256"], first)


class TestIncomplete(unittest.TestCase):
    """An award for less than the whole event must say so wherever it is shown."""

    def test_nothing_to_buy_is_an_error_not_a_free_award(self):
        with Solver([{"part": "p", "supplier": "a", "unit_cost": 1}]) as solver:
            for ask in (solver.solve, solver.sensitivity, solver.assess):
                with self.assertRaisesRegex(DataError, "no demand|no part has a demand"):
                    ask()
            self.assertEqual(solver.validate()["status"], "error")

    def test_parts_without_demand_are_named(self):
        text = "part,supplier,demand,unit_cost\np,a,10,1\nq,a,,5\n"
        with Solver() as solver:
            solver.load_text(text)
            self.assertEqual(solver.solve()["left_out"], ["q"])
            self.assertEqual(solver.assess()["solution"]["left_out"], ["q"])
        self.assertIn("NOT INCLUDED, because no demand is given: q.", cli("solve", "-", stdin=text).stdout)
        failed, answer = call("solve_allocation", csv_text=text)
        self.assertIn("NOT INCLUDED", answer)
        self.assertIn("NOT INCLUDED", cli("report", write(self, text)).stdout)

    def test_a_part_left_out_on_purpose_is_not_missing(self):
        with Solver([quote(), {"part": "q", "supplier": "s", "unit_cost": 5}]) as solver:
            self.assertNotIn("left_out", solver.solve(changes="part=q exclude"))

    def test_names_of_missing_parts_are_escaped(self):
        page = cli("report", write(self, "part,supplier,demand,unit_cost\np,a,10,1\n<h1>q</h1>,a,,5\n")).stdout
        self.assertNotIn("<h1>q", page)


class TestReports(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "Windows keeps permissions elsewhere")
    def test_a_private_report_stays_private(self):
        path = write(self, "", ".html")
        os.chmod(path, 0o600)
        cli("report", SAMPLE, "-o", path)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)

    @unittest.skipIf(os.name == "nt", "no /dev on Windows")
    def test_a_pipe_is_written_to_not_replaced(self):
        self.assertIn("</html>", cli("report", SAMPLE, "-o", "/dev/stdout").stdout)

    def test_the_command_shown_holds_no_folders(self):
        path = write(self, "", ".html")
        cli("report", os.path.join("examples", "sample.csv"), f"--output={path}")
        with open(path, encoding="utf-8") as fh:
            self.assertIn(f"p2clpfd report sample.csv --output={os.path.basename(path)}<", fh.read())


class TestAgents(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = os.path.realpath(folder.name)

    def path(self, name, text=None):
        path = os.path.join(self.folder, name)
        if text is not None:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        return path

    def test_only_quote_files_are_read(self):
        failed, text = call("validate_data", file=self.path("id_rsa", "SECRET LINE\n"))
        self.assertTrue(failed)
        self.assertNotIn("SECRET", text)

    def test_only_reports_are_replaced(self):
        profile = self.path(".bashrc", "keep")
        page = self.path("index.html", "<html>keep</html>")
        for target in (profile, page):
            self.assertTrue(call("write_report", file=SAMPLE, output_path=target, overwrite=True)[0])
            with open(target, encoding="utf-8") as fh:
                self.assertIn("keep", fh.read())
        report = self.path("award.html")
        self.assertFalse(call("write_report", file=SAMPLE, output_path=report)[0])
        self.assertTrue(call("write_report", file=SAMPLE, output_path=report)[0])
        self.assertFalse(call("write_report", file=SAMPLE, output_path=report, overwrite=True)[0])
        with open(report, encoding="utf-8") as fh:
            self.assertIn(REPORT_MARK, fh.read())
        self.assertEqual(sorted(os.listdir(self.folder)), [".bashrc", "award.html", "index.html"])

    @unittest.skipIf(os.name == "nt", "links need a privilege on Windows")
    def test_a_link_is_judged_by_where_it_leads(self):
        os.symlink(self.path(".profile", "keep"), self.path("x.html"))
        self.assertTrue(call("write_report", file=SAMPLE, output_path=self.path("x.html"), overwrite=True)[0])

    def test_folders_can_be_limited(self):
        os.environ[FOLDERS] = self.folder
        self.addCleanup(os.environ.pop, FOLDERS)
        inside = self.path("q.csv", "part,supplier,demand,unit_cost\np,a,10,1\n")
        self.assertFalse(call("validate_data", file=inside)[0])
        for outside in (SAMPLE, os.path.join(self.folder, "..", "q.csv"), self.folder + "2/q.csv"):
            failed, text = call("validate_data", file=outside)
            self.assertTrue(failed)
            self.assertIn("outside the folders", text)
        self.assertTrue(call("write_report", file=inside, output_path=os.path.join(tempfile.gettempdir(), "z.html"))[0])

    def test_a_limit_that_names_no_folder_allows_none(self):
        self.addCleanup(os.environ.pop, FOLDERS)
        for value in ("", os.pathsep):
            os.environ[FOLDERS] = value
            self.assertIn("names no folder", call("validate_data", file=SAMPLE)[1])

    def test_the_server_survives_what_it_cannot_read(self):
        lines = ["[" * 100_000, '{"id": %s, "method": "ping"}' % ("9" * 5000), '{"id": 1, "method": "\\ud800"}', '"\ufffd"', '{"id": 2, "method": "ping"}']
        out = cli("mcp", stdin="\n".join(lines) + "\n").stdout.splitlines()
        self.assertEqual(json.loads(out[-1]), {"jsonrpc": "2.0", "id": 2, "result": {}})


if __name__ == "__main__":
    unittest.main()
