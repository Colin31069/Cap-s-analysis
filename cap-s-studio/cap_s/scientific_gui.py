"""Independent window; legacy CAP-S workflow remains unchanged."""
from __future__ import annotations

from pathlib import Path
from dataclasses import replace
from queue import Empty, Queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure

from .scientific import Settings, discover, inspect_columns, load, RESULT_SUFFIX, TRANSFORMS, FIRST_N, STAGE_1_BASELINE
from .scientific_plotting import render, export_xlsx, export_csv
from .three_stage import KINDS, STAGES, STAGE_ALIGNED, NORMALIZED_KINDS, StageSettings, analyze as detect_events, read_overrides, key_for, apply_stage_transform


class ScientificWindow(tk.Toplevel):
    def __init__(self, master):
        super().__init__(master)
        self.title("CAP-S Studio | 通用科學數據分析")
        self.geometry("1180x800")
        self.minsize(900, 650)
        self.result = None
        self.stage_result = None
        self.groups = {}
        self.scanned = None
        self.queue = Queue()
        self.busy = False
        self.closed = False
        self.protocol("WM_DELETE_WINDOW", self.close)
        defaults = {"root": "", "source": "LCR", "y": "Cp (pF)", "x": "", "header": "1", "sheet": "",
                    "delimiter": "auto", "scale": "1", "interval": "", "transform": "Raw", "baseline": "1", "baseline_reference": STAGE_1_BASELINE,
                    "xlabel": "", "ylabel": "", "kind": "Scatter + Mean + Error Bar", "error": "SD", "title": "", "min_stage": "8", "guard": "3", "direction": "Auto", "snr": "6", "stage1": STAGES[0], "stage2": STAGES[1], "stage3": STAGES[2], "overrides": ""}
        self.v = {k: tk.StringVar(self, value=v) for k, v in defaults.items()}
        self.aligned = tk.BooleanVar(self, value=False)
        self.grid_enabled = tk.BooleanVar(self, value=False)
        self.status = tk.StringVar(self, value="選擇資料夾；每個資料夾為一組，每個檔案為一次重複量測。")
        self.controls = []
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        ttk.Label(outer, text="通用科學數據分析", font=("TkDefaultFont", 19, "bold")).pack(anchor="w")
        ttk.Label(outer, textvariable=self.status, wraplength=1000).pack(anchor="w", pady=6)
        body = ttk.Frame(outer)
        body.pack(fill="both", expand=True)
        left = ttk.Frame(body)
        left.pack(side="left", fill="y", padx=(0, 12))
        sc = tk.Canvas(left, width=345, highlightthickness=0)
        sc.pack(side="left", fill="y", expand=True)
        bar = ttk.Scrollbar(left, orient="vertical", command=sc.yview)
        bar.pack(side="right", fill="y")
        sc.configure(yscrollcommand=bar.set)
        panel = ttk.Frame(sc, padding=6)
        win = sc.create_window(0, 0, window=panel, anchor="nw")
        panel.bind("<Configure>", lambda e: sc.configure(scrollregion=sc.bbox("all")))
        sc.bind("<Configure>", lambda e: sc.itemconfigure(win, width=e.width))
        panel.columnconfigure(1, weight=1)
        self.panel = panel
        self.row = 0
        self.field("資料來源", "source", ("LCR", "Table"))
        self.field("資料夾", "root")
        self.button("瀏覽資料夾", self.choose)
        self.button("掃描組別", self.scan)
        ttk.Label(panel, text="選擇比較組別（可複選）").grid(row=self.row, columnspan=2, sticky="w")
        self.row += 1
        self.listbox = tk.Listbox(panel, selectmode="extended", exportselection=False, height=5)
        self.listbox.grid(row=self.row, columnspan=2, sticky="ew", pady=4)
        self.row += 1
        self.controls.append((self.listbox, "normal"))
        self.button("全選組別", self.select_all)
        self.field("表頭列（Table）", "header")
        self.field("Excel 工作表（選填）", "sheet")
        self.field("分隔符號（Table）", "delimiter", ("auto", "comma", "tab", "semicolon"))
        self.button("偵測所選組別首檔欄位", self.columns)
        self.ycombo = self.field("Y 欄位 / LCR 通道", "y", ("Cp (pF)", "D"), editable=True)
        self.xcombo = self.field("X 欄位（空白=序號）", "x", ("",), editable=True)
        self.field("取樣間隔秒（選填）", "interval")
        self.field("數值倍率", "scale")
        self.field("X 標籤（選填）", "xlabel")
        self.field("Y 標籤（選填）", "ylabel")
        self.field("Y 值轉換", "transform", TRANSFORMS)
        self.field("三階段基準來源", "baseline_reference", (STAGE_1_BASELINE, FIRST_N))
        self.field("Baseline 筆數（First N）", "baseline")
        self.field("圖表", "kind", ("Scatter + Mean + Error Bar", "Mean + Error Band", "Box Plot + Scatter", "Raw Curves", *KINDS))
        self.field("誤差", "error", ("SD", "SEM", "95% CI"))
        self.field("標題（選填）", "title")
        self.check("依 X 自動逐點對齊（僅一般 Error Band）", self.aligned)
        self.field("三階段最低穩定筆數", "min_stage")
        self.field("轉折前後排除筆數", "guard")
        self.field("第一事件方向", "direction", ("Auto", "Rise", "Fall"))
        self.field("最低訊噪比", "snr")
        for i in range(1,4):
            self.field(f"階段 {i} 名稱", f"stage{i}")
        self.field("人工位置 CSV（選填）", "overrides")
        self.button("選擇人工位置 CSV", self.choose_overrides)
        self.check("顯示格線", self.grid_enabled)
        self.button("分析與製圖", self.analyze)
        self.image_button = self.button("匯出 PNG / PDF / SVG", self.save_image)
        self.xlsx_button = self.button("匯出 Excel 數據與統計", self.save_xlsx)
        self.csv_button = self.button("匯出目前圖表 CSV", self.save_csv)
        self.review_button = self.button("檢視／修正事件位置", self.review_events)
        right = ttk.Frame(body)
        right.pack(side="right", fill="both", expand=True)
        self.figure = Figure(figsize=(8, 6), layout="constrained")
        self.ax = self.figure.add_subplot(111)
        self.ax.set_axis_off()
        self.canvas = FigureCanvasTkAgg(self.figure, master=right)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        NavigationToolbar2Tk(self.canvas, right)
        self.canvas.draw()
        self.listbox.bind("<<ListboxSelect>>", self.invalidate)
        for key, variable in self.v.items():
            variable.trace_add("write", self.update_stage_labels if key in ("stage1","stage2","stage3") else self.invalidate)
        for variable in (self.aligned, self.grid_enabled):
            variable.trace_add("write", self.invalidate)
        self.v["source"].trace_add("write", self.source_changed)
        self.invalidate()

    def field(self, label, key, options=None, editable=False):
        ttk.Label(self.panel, text=label).grid(row=self.row, column=0, sticky="w", pady=2)
        state = "normal" if options is None or editable else "readonly"
        widget = (ttk.Entry(self.panel, textvariable=self.v[key], width=17) if options is None
                  else ttk.Combobox(self.panel, textvariable=self.v[key], values=options, state=state, width=17))
        widget.grid(row=self.row, column=1, sticky="ew", pady=2)
        self.row += 1
        self.controls.append((widget, state))
        return widget

    def button(self, text, command):
        widget = ttk.Button(self.panel, text=text, command=command)
        widget.grid(row=self.row, columnspan=2, sticky="ew", pady=3)
        self.row += 1
        self.controls.append((widget, "normal"))
        return widget

    def check(self, text, variable):
        widget = ttk.Checkbutton(self.panel, text=text, variable=variable)
        widget.grid(row=self.row, columnspan=2, sticky="w", pady=2)
        self.row += 1
        self.controls.append((widget, "normal"))

    def stage_labels(self):
        return tuple(self.v[f"stage{i}"].get().strip() or STAGES[i-1] for i in range(1,4))

    def update_stage_labels(self, *_):
        # Names are presentation-only, so preserve detection and manual edits.
        if self.busy or self.stage_result is None or self.result is None:
            return
        events, settings = self.stage_result
        labels = self.stage_labels()
        self.stage_result = (events, replace(settings, labels=labels))
        kind = self.v["kind"].get()
        if kind in NORMALIZED_KINDS:
            self.ax.set_xticks([.5,1.5,2.5], labels)
        elif kind == "Stage mean + error":
            self.ax.set_xticks(range(3), labels)
        self.canvas.draw_idle()

    def invalidate(self, *_):
        if self.busy:
            return
        self.result = None
        self.stage_result = None
        self.review_button.configure(state="disabled")
        self.image_button.configure(state="disabled")
        self.xlsx_button.configure(state="disabled")
        self.csv_button.configure(state="disabled")
        self.ax.clear()
        self.ax.set_axis_off()
        self.canvas.draw_idle()

    def source_changed(self, *_):
        self.groups = {}
        self.scanned = None
        self.listbox.delete(0, "end")
        if self.v["source"].get() == "LCR":
            self.ycombo.configure(values=("Cp (pF)", "D"))
            self.v["y"].set("Cp (pF)")
            self.v["x"].set("")
        else:
            self.ycombo.configure(values=())
            self.xcombo.configure(values=("",))
            self.v["y"].set("")
        self.aligned.set(False)

    def choose(self):
        path = filedialog.askdirectory(parent=self)
        if path:
            self.v["root"].set(path)
            self.scan()

    def select_all(self):
        self.listbox.selection_set(0, "end")
        self.invalidate()

    def root_path(self):
        text = self.v["root"].get().strip()
        if not text:
            raise ValueError("請先選擇資料夾。")
        return Path(text).expanduser().resolve()

    def scan(self):
        try:
            root, source = self.root_path(), self.v["source"].get()
            groups = discover(root, source)
            if not groups:
                raise ValueError("找不到支援的檔案。")
            self.groups, self.scanned = groups, (root, source)
            self.listbox.delete(0, "end")
            for name, paths in groups.items():
                self.listbox.insert("end", f"{name} · {len(paths)} files")
            self.select_all()
            self.status.set(f"找到 {len(groups)} 組、{sum(map(len, groups.values()))} 個檔案。")
        except Exception as exc:
            self.groups, self.scanned = {}, None
            self.listbox.delete(0, "end")
            messagebox.showerror("掃描失敗", str(exc), parent=self)

    def settings(self):
        v = {k: var.get().strip() for k, var in self.v.items()}
        delim = {"auto": "auto", "comma": ",", "tab": "\t", "semicolon": ";"}[v["delimiter"]]
        return Settings(source=v["source"], y_column=v["y"], x_column=v["x"], header_row=int(v["header"]),
                        sheet=v["sheet"], delimiter=delim, scale=float(v["scale"]), transform=v["transform"],
                        baseline_points=int(v["baseline"]), interval=float(v["interval"]) if v["interval"] else None,
                        x_label=v["xlabel"], y_label=v["ylabel"],
                        baseline_reference=v["baseline_reference"] if v["kind"] in KINDS else FIRST_N)

    def selected_groups(self):
        if self.scanned != (self.root_path(), self.v["source"].get()):
            raise ValueError("資料來源或路徑已改變；請重新掃描。")
        names = list(self.groups)
        selected = {names[i]: self.groups[names[i]] for i in self.listbox.curselection()}
        if not selected:
            raise ValueError("請選擇至少一組。")
        return selected

    def columns(self):
        try:
            groups = self.selected_groups()
            names = inspect_columns(next(iter(groups.values()))[0], self.settings())
            self.ycombo.configure(values=names)
            self.xcombo.configure(values=("", *names) if self.v["source"].get() != "LCR" else ("",))
            if names and self.v["y"].get() not in names:
                self.v["y"].set(names[0])
            self.status.set("已讀取首檔表頭；分析時會驗證每個檔案。")
        except Exception as exc:
            messagebox.showerror("欄位偵測失敗", str(exc), parent=self)

    def set_busy(self, busy):
        self.busy = busy
        for widget, state in self.controls:
            widget.configure(state="disabled" if busy else state)
        if not busy and self.result is None:
            self.image_button.configure(state="disabled")
            self.xlsx_button.configure(state="disabled")
            self.csv_button.configure(state="disabled")
            self.review_button.configure(state="disabled")

    def analyze(self):
        try:
            root, groups, settings = self.root_path(), self.selected_groups(), self.settings()
            if self.v["kind"].get() == "Mean + Error Band" and not self.aligned.get():
                raise ValueError("一般 Error Band 會依 X 自動對齊。若事件時間不同，請選 Three-stage aligned 或 Event 1 / 2 aligned。")
            plot_kind = self.v["kind"].get()
            stage_settings = None
            overrides = {}
            if plot_kind in KINDS:
                stage_settings = StageSettings(min_points=int(self.v["min_stage"].get()), guard_points=int(self.v["guard"].get()),
                    direction=self.v["direction"].get(), min_snr=float(self.v["snr"].get()),
                    labels=self.stage_labels())
                overrides = read_overrides(self.v["overrides"].get().strip())
            self.invalidate()
            self.set_busy(True)
            self.status.set("分析中…")
        except Exception as exc:
            messagebox.showerror("設定錯誤", str(exc), parent=self)
            return
        def worker():
            try:
                load_settings = replace(settings, transform="Raw") if stage_settings else settings
                result = load(root, groups, load_settings, lambda a,b,c: self.queue.put(("progress", f"{a}/{b} · {c}")))
                stage = (detect_events(result,stage_settings,overrides),stage_settings) if stage_settings else None
                if stage:
                    result = apply_stage_transform(result, settings, stage[0], stage_settings)
                self.queue.put(("result", (result,stage)))
            except Exception as exc:
                self.queue.put(("error", str(exc)))
        threading.Thread(target=worker, daemon=True).start()
        self.after(80, self.poll)

    def poll(self):
        if self.closed:
            return
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "progress":
                    self.status.set(payload)
                    continue
                self.set_busy(False)
                if kind == "error":
                    self.status.set("分析失敗；沒有輸出。")
                    messagebox.showerror("分析失敗", payload, parent=self)
                    return
                try:
                    payload,stage = payload
                    self.ax.set_axis_on()
                    render(self.ax, payload, self.v["kind"].get(), self.v["error"].get(), self.v["title"].get(), self.grid_enabled.get(),stage)
                    self.canvas.draw()
                    self.result = payload
                    self.stage_result = stage
                    self.review_button.configure(state="normal" if stage else "disabled")
                    self.image_button.configure(state="normal")
                    self.xlsx_button.configure(state="normal")
                    self.csv_button.configure(state="normal")
                    self.status.set(f"完成：{len(payload.runs)} 次量測；{len(payload.notes)} 則注意事項。")
                    if payload.notes:
                        messagebox.showwarning("分析注意事項", "\n".join(payload.notes), parent=self)
                except Exception as exc:
                    self.invalidate()
                    messagebox.showerror("製圖失敗", str(exc), parent=self)
                return
        except Empty:
            self.after(80, self.poll)

    def save_image(self):
        if self.result is None:
            return
        file = filedialog.asksaveasfilename(parent=self, defaultextension=".png", filetypes=[("PNG", "*.png"), ("PDF", "*.pdf"), ("SVG", "*.svg")])
        if file:
            try:
                path = Path(file)
                if path.suffix.lower() not in {".png", ".pdf", ".svg"}:
                    raise ValueError("請使用 PNG、PDF 或 SVG 副檔名。")
                with path.open("xb") as out:
                    try:
                        self.figure.savefig(out, format=path.suffix[1:].lower(), dpi=600)
                    except Exception:
                        out.close()
                        path.unlink(missing_ok=True)
                        raise
                self.status.set(f"已匯出 {file}")
            except Exception as exc:
                messagebox.showerror("匯出失敗", str(exc), parent=self)

    def save_xlsx(self):
        if self.result is None:
            return
        file = filedialog.asksaveasfilename(parent=self, initialfile="analysis" + RESULT_SUFFIX, defaultextension=".xlsx", filetypes=[("Excel", "*.xlsx")])
        if file:
            try:
                export_xlsx(self.result, Path(file), self.v["error"].get(), self.aligned.get() and self.v["kind"].get() == "Mean + Error Band",self.stage_result,self.v["kind"].get())
                self.status.set(f"已匯出 {file}")
            except Exception as exc:
                messagebox.showerror("匯出失敗", str(exc), parent=self)

    def save_csv(self):
        if self.result is None:
            return
        file = filedialog.asksaveasfilename(parent=self, initialfile="analysis.cap-s-results.csv", defaultextension=".csv", filetypes=[("CSV", "*.csv")])
        if file:
            try:
                export_csv(self.result, Path(file), self.v["kind"].get(), self.v["error"].get(),self.stage_result)
                self.status.set(f"已匯出 {file}")
            except Exception as exc:
                messagebox.showerror("匯出失敗", str(exc), parent=self)

    def choose_overrides(self):
        path=filedialog.askopenfilename(parent=self,filetypes=[("CSV","*.csv")])
        if path:
            self.v["overrides"].set(path)

    def review_events(self):
        if self.result is None or self.stage_result is None:
            return
        import csv
        from .three_stage import detect, stage_values
        result=self.result
        events,settings=self.stage_result
        dialog=tk.Toplevel(self)
        dialog.title("事件預覽與手動校正（原始量測序號）")
        dialog.geometry("900x600")
        top=ttk.Frame(dialog,padding=8)
        top.pack(fill="x")
        keys=[key_for(result,r) for r in result.runs]
        selected=tk.StringVar(dialog,value=keys[0])
        combo=ttk.Combobox(top,textvariable=selected,values=keys,state="readonly",width=45)
        combo.pack(side="left")
        first,second=tk.StringVar(dialog),tk.StringVar(dialog)
        for name,var in (("Event 1",first),("Event 2",second)):
            ttk.Label(top,text=name).pack(side="left",padx=4)
            ttk.Entry(top,textvariable=var,width=6).pack(side="left")
        figure=Figure(figsize=(8,4),layout="constrained")
        ax=figure.add_subplot(111)
        canvas=FigureCanvasTkAgg(figure,master=dialog)
        canvas.get_tk_widget().pack(fill="both",expand=True)
        def update():
            k=selected.get()
            r=result.runs[keys.index(k)]
            e=events[k]
            first.set(str(e.first+1));second.set(str(e.second+1))
            ax.clear()
            ref=r.channels.get("Cp (pF)",r.raw)
            ax.plot(range(1,len(ref)+1),ref)
            ax.axvline(e.first+1,color="green",linestyle="--")
            ax.axvline(e.second+1,color="red",linestyle="--")
            ax.set_xlabel("Measurement index")
            ax.set_ylabel("Cp (pF)" if r.channels else result.settings.y_column)
            canvas.draw_idle()
        def apply():
            nonlocal events, result
            try:
                k=selected.get();r=result.runs[keys.index(k)]
                ref=r.channels.get("Cp (pF)",r.raw)
                replacement=detect(ref,settings,(int(first.get())-1,int(second.get())-1))
                revised_events = {**events, k: replacement}
                revised_result = apply_stage_transform(result, result.settings, revised_events, settings)
                revised_stage = (revised_events, settings)
                render(self.ax,revised_result,self.v["kind"].get(),self.v["error"].get(),self.v["title"].get(),self.grid_enabled.get(),revised_stage)
                events, result = revised_events, revised_result
                self.stage_result, self.result = revised_stage, revised_result
                self.canvas.draw_idle()
                update()
            except Exception as exc:
                messagebox.showerror("校正失敗",str(exc),parent=dialog)
        def save_positions():
            path=filedialog.asksaveasfilename(parent=dialog,initialfile="events.cap-s-results.csv",defaultextension=".csv")
            if not path:
                return
            try:
                if not path.lower().endswith(".cap-s-results.csv"):
                    raise ValueError("檔名須以 .cap-s-results.csv 結尾。")
                with open(path,"x",encoding="utf-8-sig",newline="") as f:
                    writer=csv.writer(f);writer.writerow(["File","Event 1 index","Event 2 index"])
                    for key,e in events.items():
                        writer.writerow([key,e.first+1,e.second+1])
                messagebox.showinfo("已匯出","下次分析可選擇此人工位置 CSV。",parent=dialog)
            except Exception as exc:
                messagebox.showerror("匯出失敗",str(exc),parent=dialog)
        ttk.Button(top,text="套用修正",command=apply).pack(side="left",padx=5)
        ttk.Button(dialog,text="儲存事件位置 CSV",command=save_positions).pack(pady=6)
        combo.bind("<<ComboboxSelected>>",lambda _:update())
        update()
        dialog.transient(self)
        dialog.grab_set()

    def close(self):
        self.closed = True
        self.destroy()
