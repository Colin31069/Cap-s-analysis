import tempfile
import unittest
from pathlib import Path
import numpy as np
from matplotlib.figure import Figure
from openpyxl import load_workbook
from cap_s.scientific import Settings, Run, Result, STAGE_1_BASELINE, FIRST_N, transform_values
from cap_s.three_stage import STAGE_ALIGNED, StageSettings, detect, analyze, curves, stage_values, metrics, read_overrides, apply_stage_transform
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

    def test_stage_aligned_title_and_labels_do_not_change_y(self):
        from dataclasses import replace
        y=self.response(20,55,80)
        root=Path(".").resolve()
        run=Run("G",root/"sample.csv",np.arange(len(y)),y,y,{}, {})
        result=Result(root,Settings(source="Table",y_column="Voltage (V)"),(run,),())
        stage=StageSettings(labels=("Air","Water","Removal"))
        events=analyze(result,stage)
        fig=Figure()
        ax=fig.add_subplot()
        render(ax,result,STAGE_ALIGNED,stage=(events,stage))
        self.assertEqual(ax.get_title(),"Three-stage aligned — Raw Y (Mean ± SD)")
        self.assertEqual(ax.get_ylabel(),"Voltage (V)")
        self.assertIn("normalized X-axis",ax.get_xlabel())
        self.assertEqual([t.get_text() for t in ax.get_xticklabels()],["Air","Water","Removal"])
        data_before=curves(result,events,stage,STAGE_ALIGNED)
        renamed=replace(stage,labels=("Air, dry","Water","After removal"))
        data_after=curves(result,events,renamed,"Three-stage normalized")
        for before,after in zip(data_before,data_after):
            np.testing.assert_array_equal(before[2],after[2])
            np.testing.assert_array_equal(before[3][0],after[3][0])
        for transform, text in (("Delta","Baseline-subtracted Y"),("Percent","Relative Y (%)")):
            modified=replace(result,settings=replace(result.settings,transform=transform))
            render(ax,modified,STAGE_ALIGNED,stage=(events,renamed))
            self.assertIn(text,ax.get_title())
        render(ax,result,STAGE_ALIGNED,title="Custom title",stage=(events,stage))
        self.assertEqual(ax.get_title(),"Custom title")

    def test_live_stage_names_preserve_event_object(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from cap_s.scientific_gui import ScientificWindow
        events={"sample":detect(self.response(20,55,80))}
        fig=Figure()
        ax=fig.add_subplot()
        window=SimpleNamespace(busy=False,result=object(),stage_result=(events,StageSettings()),ax=ax,
                               canvas=Mock(),v={k:SimpleNamespace(get=lambda v=v:v) for k,v in {
                                   "stage1":"Air","stage2":"Water, 1 mL","stage3":"","kind":STAGE_ALIGNED}.items()})
        window.stage_labels=lambda:ScientificWindow.stage_labels(window)
        ScientificWindow.update_stage_labels(window)
        self.assertIs(window.stage_result[0],events)
        self.assertEqual(window.stage_result[1].labels,("Air","Water, 1 mL","Stage 3"))
        self.assertEqual([t.get_text() for t in ax.get_xticklabels()],["Air","Water, 1 mL","Stage 3"])
        window.canvas.draw_idle.assert_called_once()

    def test_per_run_stage_baseline_and_all_transforms(self):
        from dataclasses import replace
        root=Path(".").resolve()
        runs=[]
        for name,b,f in (("a",2.,2.),("b",4.,2.)):
            y=np.r_[np.full(20,b),np.full(30,b*f),np.full(30,b)]
            y[0]=b*1.1
            runs.append(Run("G",root/f"{name}.csv",np.arange(len(y)),y,y,{},{}))
        result=Result(root,Settings(source="Table", y_column="C (pF)"),tuple(runs),())
        stage=StageSettings(min_points=5,guard_points=2)
        events=analyze(result,stage)
        for mode,expected in (("Raw",None),("Normalized",1.),("Delta",0.),("Percent",0.)):
            requested=replace(result.settings,transform=mode,baseline_reference=STAGE_1_BASELINE)
            transformed=apply_stage_transform(result,requested,events,stage)
            for old,new in zip(result.runs,transformed.runs):
                np.testing.assert_array_equal(old.raw,new.raw)
                if expected is not None:
                    np.testing.assert_allclose(stage_values(new,events[new.path.name],stage)[0],expected,atol=1e-12)
                    self.assertEqual(new.baseline_count,18)
                else:
                    np.testing.assert_array_equal(new.y,old.y)
        first=replace(result.settings,transform="Normalized",baseline_reference=FIRST_N,baseline_points=1)
        self.assertAlmostEqual(apply_stage_transform(result,first,events,stage).runs[0].baseline,2.2)
        # After an event correction, recompute the actual stage reference.
        requested=replace(result.settings,transform="Normalized",baseline_reference=STAGE_1_BASELINE)
        old=apply_stage_transform(result,requested,events,stage)
        changed={**events,"a.csv":detect(result.runs[0].raw,stage,override=(18,50))}
        new=apply_stage_transform(old,requested,changed,stage)
        self.assertNotEqual(new.runs[0].baseline,old.runs[0].baseline)
        self.assertEqual(new.runs[1].baseline,old.runs[1].baseline)
        self.assertAlmostEqual(stage_values(new.runs[0],changed["a.csv"],stage)[0],1.)

    def test_normalized_zero_and_export_reference(self):
        with self.assertRaisesRegex(ValueError,"Baseline"):
            transform_values([0,1],"Normalized",0.)
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            y=self.response(20,55,80)
            run=Run("A",root/"a.csv",np.arange(len(y)),y,y,{}, {})
            result=Result(root,Settings(source="Table",y_column="Cp (pF)"),(run,),())
            stage=StageSettings()
            events=analyze(result,stage)
            from dataclasses import replace
            requested=replace(result.settings,transform="Normalized",baseline_reference=STAGE_1_BASELINE)
            result=apply_stage_transform(result,requested,events,stage)
            fig=Figure();ax=fig.add_subplot()
            render(ax,result,STAGE_ALIGNED,stage=(events,stage))
            self.assertIn("Normalized Y",ax.get_title())
            self.assertIn("unitless",ax.get_ylabel())
            path=root/"out.cap-s-results.xlsx"
            export_xlsx(result,path,stage=(events,stage),kind=STAGE_ALIGNED)
            book=load_workbook(path,data_only=True)
            try:
                self.assertAlmostEqual(book["Run summary"]["H2"].value,result.runs[0].baseline)
                self.assertEqual(book["Stage plot"]["M2"].value,"Normalized")
                self.assertEqual(book["Stage plot"]["N2"].value,STAGE_1_BASELINE)
            finally:
                book.close()

    def test_metrics(self):
        self.assertEqual(metrics([1,2,1]),(1,2,1,1,100,100,0))
