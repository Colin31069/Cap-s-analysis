"""Plot and export the independent general-analysis result."""
from __future__ import annotations

from pathlib import Path
import numpy as np

from .plotting import ERROR_BAND_COLORS
from .scientific import grouped, stats, pointwise, run_means, error_width, RESULT_SUFFIX


def render(ax, result, kind, error="SD", title="", grid=False):
    ax.clear()
    groups = grouped(result)
    if kind in {"Mean + Error Band", "Raw Curves"}:
        for i, (name, runs) in enumerate(groups.items()):
            color = ERROR_BAND_COLORS[i % len(ERROR_BAND_COLORS)]
            if kind == "Raw Curves":
                for j, run in enumerate(runs):
                    ax.plot(run.x, run.y, color=color, alpha=.65, label=f"{name} (n={len(runs)})" if j == 0 else None)
            else:
                x, (mean, sd, sem, n) = pointwise(runs)
                ax.plot(x, mean, color=color, label=f"{name} (n={n})", marker="." if len(x) == 1 else None)
                if n > 1:
                    width = error_width(sd, sem, n, error)
                    ax.fill_between(x, mean - width, mean + width, color=color, alpha=.20)
        ax.set_xlabel(result.settings.x_name)
        ax.legend(loc="best", fontsize=8)
    elif kind in {"Scatter + Mean + Error Bar", "Box Plot + Scatter"}:
        for i, (name, runs) in enumerate(groups.items(), 1):
            color = ERROR_BAND_COLORS[(i-1) % len(ERROR_BAND_COLORS)]
            values = run_means(runs)
            mean, sd, sem, n = stats(values)
            offsets = np.linspace(-.13, .13, n) if n > 1 else [0]
            if kind == "Box Plot + Scatter":
                ax.boxplot(values, positions=[i], widths=.42, patch_artist=True, showfliers=False,
                           manage_ticks=False, boxprops={"facecolor": color, "alpha": .18})
            ax.scatter(i + np.asarray(offsets), values, color=color, alpha=.65, zorder=3)
            if kind == "Scatter + Mean + Error Bar":
                width = error_width(sd, sem, n, error) if n > 1 else None
                ax.errorbar(i, mean, yerr=width, color=color, marker="s", capsize=4, zorder=4)
        ax.set_xticks(range(1, len(groups)+1), [f"{k}\n(n={len(v)})" for k,v in groups.items()], rotation=20, ha="right")
        ax.set_xlabel("Experimental group")
    else:
        raise ValueError("未知圖表類型。")
    ax.set_ylabel(result.settings.y_name)
    ax.set_title(title or (f"{kind} ({error})" if kind in {"Mean + Error Band", "Scatter + Mean + Error Bar"} else kind))
    ax.grid(grid, alpha=.25) if grid else ax.grid(False)


def _append(ws, row):
    # Force text cells to be strings, including formula-looking file/group names.
    from openpyxl.cell import WriteOnlyCell
    cells = []
    for value in row:
        if isinstance(value, (np.floating, float)):
            value = float(value)
            if not np.isfinite(value):
                value = None
        if isinstance(value, np.integer):
            value = int(value)
        c = WriteOnlyCell(ws, value=value)
        if isinstance(value, str):
            c.data_type = "s"
        cells.append(c)
    ws.append(cells)


def export_xlsx(result, path: Path, error="SD", include_pointwise=False):
    """Export each run and full raw LCR channels; never overwrite source or output."""
    from openpyxl import Workbook
    path = Path(path)
    if not path.name.lower().endswith(RESULT_SUFFIX):
        raise ValueError(f"輸出檔名需以 {RESULT_SUFFIX} 結尾。")
    if path.exists():
        raise FileExistsError("檔案已存在，請使用另一個名稱。")
    # Validate before opening the output.
    groups = grouped(result)
    curves = {name: pointwise(runs) for name, runs in groups.items()} if include_pointwise else {}
    max_rows, max_cols = 1_048_576, 16_384
    if (sum(len(r.x) for r in result.runs) + 1 > max_rows
            or len(result.runs) + 1 > max_cols
            or sum(len(x) for x, _ in curves.values()) + 1 > max_rows
            or len(result.runs) + 1 > max_rows
            or sum(1 + len(r.metadata) for r in result.runs) + len(vars(result.settings)) + len(result.notes) + 3 > max_rows):
        raise ValueError("超過 Excel 工作表大小限制；請分批選取組別。")
    wb = Workbook(write_only=True)
    provenance = wb.create_sheet("Settings")
    _append(provenance, ["Setting", "Value"])
    for key, value in vars(result.settings).items():
        _append(provenance, [key, str(value)])
    _append(provenance, ["Error", error])
    _append(provenance, ["Pointwise", str(include_pointwise)])
    _append(provenance, ["Inference", "95% CI assumes independent run means; technical repeats are not independent specimens."])
    for note in result.notes:
        _append(provenance, ["Note", note])
    for run in result.runs:
        _append(provenance, ["Source", str(run.path.relative_to(result.root))])
        for key, value in run.metadata.items():
            _append(provenance, [f"{run.path.relative_to(result.root)}: {key}", value])
    summary = wb.create_sheet("Group summary")
    _append(summary, ["Group", "n (runs)", "Mean of run means", "SD", "SEM", "95% CI lower", "95% CI upper", "CV (%)"])
    samples = wb.create_sheet("Run summary")
    _append(samples, ["Group", "File", "Points", "Mean", "Within-run SD", "Min", "Max"])
    for name, runs in groups.items():
        means = run_means(runs)
        mean, sd, sem, n = stats(means)
        ci = error_width(sd, sem, n, "95% CI")
        _append(summary, [name, n, mean, sd, sem, mean-ci, mean+ci, sd/abs(mean)*100 if mean != 0 and result.settings.transform == "Raw" else None])
        for run in runs:
            _append(samples, [name, str(run.path.relative_to(result.root)), len(run.y), np.mean(run.y),
                              np.std(run.y, ddof=1) if len(run.y)>1 else None, np.min(run.y), np.max(run.y)])
    channels = ("Cp (pF)", "D") if result.settings.source == "LCR" else ()
    # Untransformed instrument channels and the exact plotted data, long-format for arbitrary X.
    # For LCR additionally provide wide sheets with all original values and empty trailing cells.
    if channels:
        for channel in channels:
            ws = wb.create_sheet(channel)
            _append(ws, ["Index"] + [str(r.path.relative_to(result.root)) for r in result.runs])
            for i in range(max(len(r.x) for r in result.runs)):
                _append(ws, [i+1] + [r.channels[channel][i] if i<len(r.x) else None for r in result.runs])
    for channel in channels:
        ws = wb.create_sheet("Cp raw statistics" if channel == "Cp (pF)" else "D raw statistics")
        _append(ws, ["Group", "n (runs)", "Mean of run means", "SD", "SEM", "95% CI lower", "95% CI upper"])
        for name, runs in groups.items():
            mean, sd, sem, n = stats([np.mean(r.channels[channel]) for r in runs])
            ci = error_width(sd, sem, n, "95% CI")
            _append(ws, [name, n, mean, sd, sem, mean-ci, mean+ci])
    raw = wb.create_sheet("Analyzed data")
    _append(raw, ["Group", "File", result.settings.x_name, "Selected scaled raw", result.settings.y_name])
    for run in result.runs:
        for x, original, y in zip(run.x, run.raw, run.y):
            _append(raw, [run.group, str(run.path.relative_to(result.root)), x, original, y])
    if include_pointwise:
        ws = wb.create_sheet("Pointwise")
        _append(ws, ["Group", result.settings.x_name, "n", "Mean", "SD", "SEM", "Lower", "Upper"])
        for name, (x, (mean, sd, sem, n)) in curves.items():
            width = error_width(sd, sem, n, error)
            for i, value in enumerate(x):
                _append(ws, [name, value, n, mean[i], sd[i], sem[i], mean[i]-width[i], mean[i]+width[i]])
    # Exclusive creation even if another program creates the file during export.
    with path.open("xb") as out:
        try:
            wb.save(out)
        except Exception:
            out.close()
            path.unlink(missing_ok=True)
            raise


def export_csv(result, path: Path, kind, error="SD"):
    """Export plotted curve statistics or individual run means, with source labels."""
    import csv
    from .csv_safety import spreadsheet_safe_cell
    path = Path(path)
    if not path.name.lower().endswith(".cap-s-results.csv"):
        raise ValueError("輸出檔名需以 .cap-s-results.csv 結尾。")
    groups = grouped(result)
    curves = {name: pointwise(runs) for name, runs in groups.items()} if kind == "Mean + Error Band" else {}
    def safe(row):
        return ["" if isinstance(v, (float, np.floating)) and not np.isfinite(v)
                else spreadsheet_safe_cell(v) for v in row]
    with path.open("x", encoding="utf-8-sig", newline="") as out:
        try:
            writer = csv.writer(out)
            if curves:
                writer.writerow(["Group", "X", "n", "Mean", "SD", "SEM", "Lower", "Upper", "Error", "Y label", "Source files"])
                for name, (x, (mean, sd, sem, n)) in curves.items():
                    width = error_width(sd, sem, n, error)
                    files = "; ".join(str(r.path.relative_to(result.root)) for r in groups[name])
                    for i, value in enumerate(x):
                        writer.writerow(safe([name, value, n, mean[i], sd[i], sem[i], mean[i]-width[i], mean[i]+width[i], error, result.settings.y_name, files]))
            elif kind == "Raw Curves":
                writer.writerow(["Group", "File", "X", "Y", "Y label"])
                for run in result.runs:
                    for x, y in zip(run.x, run.y):
                        writer.writerow(safe([run.group, str(run.path.relative_to(result.root)), x, y, result.settings.y_name]))
            else:
                writer.writerow(["Group", "File", "Points", "Run mean", "n (runs)", "Group mean", "SD", "SEM", "Lower", "Upper", "Error", "Y label"])
                for name, runs in groups.items():
                    means = run_means(runs)
                    mean, sd, sem, n = stats(means)
                    width = error_width(sd, sem, n, error)
                    for run, run_mean in zip(runs, means):
                        writer.writerow(safe([name, str(run.path.relative_to(result.root)), len(run.x), run_mean, n, mean, sd, sem, mean-width, mean+width, error, result.settings.y_name]))
        except Exception:
            out.close()
            path.unlink(missing_ok=True)
            raise
