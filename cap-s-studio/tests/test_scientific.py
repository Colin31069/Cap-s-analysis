from __future__ import annotations
import tempfile
import unittest
from pathlib import Path

import numpy as np
from openpyxl import Workbook, load_workbook
from matplotlib.figure import Figure

from cap_s.scientific import (Settings, discover, inspect_columns, load, pointwise, stats,
                              grouped, run_means, error_width, read_run)
from cap_s.scientific_plotting import render, export_xlsx, export_csv


class ScientificTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def lcr(self, folder, name, cp, freq="100.0 kHz"):
        path = self.root / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('"MEAS DATA"\n\n"File name","original.CSV"\n"FREQ","' + freq +
                        '"\n"LEVEL","1.00  V"\n"FUNC","Cp/D"\n"Primary","Secondary","Mon1","Mon2","BIN"\n'
                        '"Cp(F)","D( )","OFF","OFF","ON"\n' +
                        "\n".join(f"{v}E-12,0.014,0,0,9" for v in cp) + "\n")
        return path

    def test_normalized_generic_first_n_and_zero(self):
        from cap_s.scientific import Settings, read_run
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/"sample.csv"
            path.write_text("Y\n2\n4\n6\n")
            run=read_run(path,"G",Settings(source="Table",y_column="Y",transform="Normalized",baseline_points=2))
            np.testing.assert_allclose(run.y,[2/3,4/3,2])
            self.assertEqual(run.baseline,3.)
            self.assertEqual(run.baseline_count,2)
            path.write_text("Y\n0\n2\n")
            with self.assertRaisesRegex(ValueError,"Baseline"):
                read_run(path,"G",Settings(source="Table",y_column="Y",transform="Normalized"))

    def test_27_repeats_two_pieces_and_excel(self):
        for group, count in [("gap 0.5",5), ("gap 0.7",5), ("gap 0.9",5), ("gap 1.1",6), ("gap 1.1 第二片",6)]:
            for i in range(count):
                self.lcr(group, f"MEAS{i+1:04}.CSV", [1, 2, 3] if i else [1, 2])
        groups = discover(self.root, "LCR")
        result = load(self.root, groups, Settings())
        self.assertEqual(len(result.runs), 27)
        self.assertEqual(list(grouped(result)), list(groups))
        first = grouped(result)["gap 0.5"]
        x, (mean, sd, sem, n) = pointwise(first)
        np.testing.assert_allclose(x, [1,2])
        np.testing.assert_allclose(mean, [1,2])
        self.assertEqual(n, 5)
        np.testing.assert_allclose(run_means(first), [1.5,2,2,2,2])
        out = self.root / "analysis.cap-s-results.xlsx"
        export_xlsx(result, out, include_pointwise=True)
        with out.open("rb") as f:
            book = load_workbook(f, data_only=True)
            try:
                self.assertEqual(book["Cp (pF)"].max_column, 28)
                self.assertEqual(book["D"]["B2"].value, .014)
                self.assertIsNone(book["Cp (pF)"]["B4"].value)
                self.assertAlmostEqual(book["Group summary"]["C2"].value, 1.9)
                self.assertEqual(book["Pointwise"]["C2"].value, 5)
            finally:
                book.close()
        self.assertNotIn(out, sum(discover(self.root, "Table").values(), []))
        csv_out = self.root / "analysis.cap-s-results.csv"
        export_csv(result, csv_out, "Mean + Error Band")
        self.assertIn("Source files", csv_out.read_text(encoding="utf-8-sig").splitlines()[0])
        self.assertNotIn(csv_out, sum(discover(self.root, "Table").values(), []))
        with self.assertRaises(FileExistsError):
            export_csv(result, csv_out, "Mean + Error Band")
        with self.assertRaises(FileExistsError):
            export_xlsx(result, out)

    def test_condition_mismatch_rejected(self):
        self.lcr("gap", "1.csv", [1,2])
        self.lcr("gap", "2.csv", [1,2], "10 kHz")
        with self.assertRaisesRegex(ValueError, "頻率"):
            load(self.root, discover(self.root, "LCR"), Settings())

    def test_table_csv_and_xlsx_user_column(self):
        csv = self.root / "group" / "1.CSV"
        csv.parent.mkdir()
        csv.write_text("instrument notes\nTime;Pressure\n0;2\n1;4\n2;6\n")
        book = Workbook()
        sheet = book.active
        sheet.title = "Measurements"
        sheet.append(["notes"])
        sheet.append(["Time", "Pressure"])
        sheet.append([0, 4])
        sheet.append([2, 8])
        book.save(csv.parent / "2.xlsx")
        s = Settings(source="Table", y_column="Pressure", x_column="Time", header_row=2, sheet="Measurements", transform="Delta", baseline_points=1)
        self.assertEqual(inspect_columns(csv, s), ["Time", "Pressure"])
        result = load(self.root, discover(self.root, "Table"), s)
        x, (mean, sd, sem, n) = pointwise(result.runs)
        np.testing.assert_allclose(x, [0,2])
        np.testing.assert_allclose(mean, [0,4])
        for kind in ("Mean + Error Band", "Scatter + Mean + Error Bar", "Raw Curves", "Box Plot + Scatter"):
            fig = Figure()
            ax = fig.add_subplot()
            render(ax, result, kind, "95% CI")
            self.assertTrue(ax.has_data())

    def test_reject_interior_missing_nonmonotonic_or_ambiguous(self):
        path = self.root / "1.csv"
        s = Settings(source="Table", y_column="Y", x_column="X")
        for content in ["X,Y\n1,2\n\n3,4\n", "X,Y\n2,2\n1,4\n", "X,Y,Y\n1,2,3\n", "X,Y\n1,nan\n"]:
            path.write_text(content)
            with self.assertRaises(ValueError):
                read_run(path, ".", s)

    def test_single_run_no_uncertainty_and_t_ci(self):
        mean, sd, sem, n = stats([3.0])
        self.assertTrue(np.isnan(sd))
        self.assertTrue(np.isnan(error_width(sd, sem, n, "95% CI")))
        self.assertAlmostEqual(error_width(2, 1, 5, "95% CI"), 2.7764)

    def test_no_common_x_and_export_formula_safety(self):
        group = self.root / "=1+2"
        group.mkdir()
        (group / "1.tsv").write_text("X\tY\n1\t3\n")
        (group / "2.tsv").write_text("X\tY\n2\t5\n")
        s = Settings(source="Table", x_column="X", y_column="Y")
        result = load(self.root, discover(self.root, "Table"), s)
        with self.assertRaises(ValueError):
            pointwise(result.runs)
        out = self.root / "analysis.cap-s-results.xlsx"
        export_xlsx(result, out)
        book = load_workbook(out)
        try:
            cell = book["Group summary"]["A2"]
            self.assertEqual(cell.value, "=1+2")
            self.assertEqual(cell.data_type, "s")
        finally:
            book.close()


if __name__ == "__main__":
    unittest.main()
