import tempfile
import unittest
from pathlib import Path
import numpy as np
from matplotlib.figure import Figure
from openpyxl import load_workbook
from cap_s.scientific import Settings, Run, Result
from cap_s.three_stage import StageSettings, detect, analyze, curves, stage_values, metrics, read_overrides
from cap_s.scientific_plotting import render, export_xlsx, export_csv


class ThreeStageTests(unittest.TestCase):
    def response(self,a,b,n,direction=1):
        rng=np.random.default_rng(19+n)
        y=np.zeros(n)+5+ rng.normal(0,.015,n)
        y[a:b]+=direction*2
        return y

    def test_no_fixed_indices_and_both_directions(self):
        for a,b,n,d in [(25,81,105,1),(43,130,164,-1),(10,35,49,1)]:
            ev=detect(self.response(a,b,n,d),StageSettings(min_points=5,guard_points=2))
            self.assertEqual((ev.first,ev.second),(a,b))
            self.assertEqual(ev.direction,"Rise" if d==1 else "Fall")

    def test_flat_or_spike_fails_closed(self):
        for y in [np.ones(100),np.r_[np.ones(50),100,np.ones(49)],np.r_[np.ones(50),np.ones(50)*5]]:
            with self.assertRaises(ValueError):
                detect(y)

    def test_manual_validation(self):
        y=self.response(22,72,100)
        ev=detect(y,override=(23,73))
        self.assertTrue(ev.manual)
        with self.assertRaises(ValueError):
            detect(y,override=(5,6))

    def test_alignment_exports_and_shared_cp_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            runs=[]
            for i,(a,b,n) in enumerate([(22,72,100),(25,81,112)]):
                cp=self.response(a,b,n)
                d=-cp
                runs.append(Run("A",root/f"{i}.csv",np.arange(n),d,d,{},
                                {"Cp (pF)":cp,"D":d}))
            result=Result(root,Settings(y_column="D"),tuple(runs),())
            settings=StageSettings()
            events=analyze(result,settings)
            self.assertEqual(events["0.csv"].first,22)
            self.assertEqual(events["1.csv"].second,81)
            for kind in ("Event 1 aligned","Event 2 aligned","Three-stage normalized","Stage mean + error"):
                data=curves(result,events,settings,kind)
                self.assertEqual(data[0][-1][-1],2)
                fig=Figure()
                ax=fig.add_subplot()
                render(ax,result,kind,stage=(events,settings))
                self.assertTrue(ax.has_data())
            export_xlsx(result,root/"out.cap-s-results.xlsx",stage=(events,settings),kind="Three-stage normalized")
            book=load_workbook(root/"out.cap-s-results.xlsx",data_only=True)
            try:
                self.assertEqual(book["Events"]["C2"].value,23)
                self.assertEqual(book["Stage runs"]["C2"].value,"Cp (pF)")
                self.assertEqual(book["Stage runs"]["C3"].value,"D")
                self.assertEqual(book["Stage plot"]["D2"].value,2)
            finally:
                book.close()
            export_csv(result,root/"out.cap-s-results.csv","Event 1 aligned",stage=(events,settings))
            self.assertIn("Plot kind",(root/"out.cap-s-results.csv").read_text())
            manual=root/"positions.cap-s-results.csv"
            manual.write_text("File,Event 1 index,Event 2 index\n0.csv,24,74\n")
            corrected=analyze(result,settings,read_overrides(manual))
            self.assertEqual(corrected["0.csv"].first,23)
            self.assertTrue(corrected["0.csv"].manual)

    def test_single_run_stage_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            y=self.response(20,55,80)
            run=Run("single",root/"one.csv",np.arange(len(y)),y,y,{}, {})
            result=Result(root,Settings(source="Table",y_column="Y"),(run,),())
            settings=StageSettings()
            events=analyze(result,settings)
            path=root/"single.cap-s-results.xlsx"
            export_xlsx(result,path,stage=(events,settings),kind="Stage mean + error")
            with path.open("rb") as f:
                book=load_workbook(f,data_only=True)
                try:
                    self.assertIsNone(book["Stage group stats"]["F2"].value)
                finally:
                    book.close()

    def test_metrics(self):
        self.assertEqual(metrics([1,2,1]),(1,2,1,1,100,100,0))
