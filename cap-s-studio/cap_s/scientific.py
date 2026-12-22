"""Read-only, format-independent descriptive analysis, separate from drop alignment."""
from __future__ import annotations

import csv
import math
import os
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import numpy as np

from .filesystem import natural_sort_key
from .metadata import load_experiment_metadata
from .exclusions import current_excluded_file_names, unhonored_excluded_samples

FORMATS = {".csv", ".tsv", ".txt", ".xlsx"}
RESULT_SUFFIX = ".cap-s-results.xlsx"
LCR_CHANNELS = {"Cp (pF)": "Cp(F)", "D": "D()"}
TRANSFORMS = ("Raw", "Normalized", "Delta", "Percent")
FIRST_N = "First N points"
STAGE_1_BASELINE = "Stage 1 stable mean"


@dataclass(frozen=True)
class Settings:
    source: str = "LCR"
    y_column: str = "Cp (pF)"
    x_column: str = ""
    header_row: int = 1
    sheet: str = ""
    delimiter: str = "auto"
    x_label: str = ""
    y_label: str = ""
    scale: float = 1.0
    transform: str = "Raw"
    baseline_points: int = 1
    interval: float | None = None
    baseline_reference: str = FIRST_N

    @property
    def x_name(self):
        return self.x_label or self.x_column or ("Elapsed time (s)" if self.interval is not None else "Measurement index")

    @property
    def y_name(self):
        base = self.y_label or self.y_column
        if self.transform == "Normalized":
            if not self.y_label and self.y_column in ("Cp (pF)", "D"):
                return "Cp / Cp₀ (unitless)" if self.y_column == "Cp (pF)" else "D / D₀ (unitless)"
            return "Y / Y₀ (unitless)"
        if self.transform == "Percent":
            return "Relative change (%)"
        return "Δ " + base if self.transform == "Delta" else base


@dataclass(frozen=True)
class Run:
    group: str
    path: Path
    x: np.ndarray
    raw: np.ndarray
    y: np.ndarray
    metadata: dict[str, str]
    channels: dict[str, np.ndarray]
    baseline: float | None = None
    baseline_count: int | None = None


@dataclass(frozen=True)
class Result:
    root: Path
    settings: Settings
    runs: tuple[Run, ...]
    notes: tuple[str, ...]


def discover(root: Path, source: str, max_depth: int = 3) -> dict[str, list[Path]]:
    root = root.resolve()
    if not root.is_dir():
        raise ValueError("請選擇有效資料夾。")
    extensions = {".csv"} if source == "LCR" else FORMATS
    groups = {}
    def failed(error):
        raise error
    for current, dirs, files in os.walk(root, followlinks=False, onerror=failed):
        folder = Path(current)
        relative = folder.relative_to(root)
        dirs[:] = [d for d in dirs if not d.startswith(".") and not (folder / d).is_symlink() and len(relative.parts) < max_depth]
        paths = [folder / f for f in files if not f.startswith((".", "~$"))
                 and not f.lower().endswith((RESULT_SUFFIX, ".cap-s-results.csv"))
                 and (folder / f).suffix.lower() in extensions and not (folder / f).is_symlink()]
        if paths:
            groups[str(relative)] = sorted(paths, key=lambda p: natural_sort_key(p.name))
    return dict(sorted(groups.items(), key=lambda pair: natural_sort_key(pair[0])))


def _delimited_rows(path: Path, delimiter: str, header_row: int):
    raw = path.read_bytes()
    for encoding in ("utf-8-sig", "cp950", "utf-16"):
        try:
            content = raw.decode(encoding)
            if "\x00" in content:
                continue
            break
        except UnicodeError:
            pass
    else:
        raise ValueError("無法辨識文字編碼。")
    import io
    if delimiter == "auto":
        probe = "\n".join(content.splitlines()[header_row - 1:header_row + 8])
        try:
            delimiter = csv.Sniffer().sniff(probe, delimiters=",\t;").delimiter
        except csv.Error:
            delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    return list(csv.reader(io.StringIO(content), delimiter=delimiter))


def _table(path: Path, settings: Settings):
    if path.suffix.lower() != ".xlsx":
        return _delimited_rows(path, settings.delimiter, settings.header_row)
    from openpyxl import load_workbook
    with path.open("rb") as handle:
        book = load_workbook(handle, read_only=True, data_only=True)
        try:
            sheet = book[settings.sheet] if settings.sheet else book.worksheets[0]
            return list(sheet.values)
        finally:
            book.close()


def _clean(value):
    return "" if value is None else str(value).strip()


def _blank(row):
    return not any(_clean(v) for v in row)


def _header(row):
    return [_clean(v) for v in row]


def _numeric(row, col, line):
    try:
        value = row[col]
        if isinstance(value, bool):
            raise ValueError
        number = float(value)
        if not math.isfinite(number):
            raise ValueError
    except (ValueError, TypeError, IndexError) as exc:
        raise ValueError(f"第 {line} 列第 {col + 1} 欄不是有效有限數值。") from exc
    return number


def _column(header, name):
    if header.count(name) != 1:
        raise ValueError(f"欄位 {name!r} 缺失或重複。")
    return header.index(name)


def _data(rows, start, columns):
    end = len(rows)
    while end > start and _blank(rows[end - 1]):
        end -= 1
    if end <= start:
        raise ValueError("沒有數據。")
    return np.asarray([[_numeric(row, col, i + 1) for col in columns]
                       for i, row in enumerate(rows[start:end], start)], dtype=float)


def transform_values(raw, transform, baseline=None):
    raw = np.asarray(raw, dtype=float)
    if transform not in TRANSFORMS:
        raise ValueError("未知數據轉換。")
    if transform == "Raw":
        y = raw.copy()
    else:
        if baseline is None or not np.isfinite(baseline):
            raise ValueError("Baseline 必須是有限數值。")
        if transform in ("Normalized", "Percent") and baseline == 0:
            raise ValueError("Baseline 為零，無法計算歸一化或相對變化。")
        if transform == "Normalized":
            y = raw / baseline
        elif transform == "Delta":
            y = raw - baseline
        else:
            y = (raw - baseline) / baseline * 100
    if not np.all(np.isfinite(y)):
        raise ValueError("數值轉換溢位或含非有限值。")
    return y


def read_run(path: Path, group: str, settings: Settings) -> Run:
    if settings.source not in {"LCR", "Table"}:
        raise ValueError("不支援的來源。")
    if settings.header_row < 1 or settings.baseline_points < 1 or not math.isfinite(settings.scale) or settings.scale == 0:
        raise ValueError("表頭與 baseline 筆數需為正整數；倍率需為非零有限數值。")
    metadata = {}
    channels = {}
    if settings.source == "LCR":
        rows = _delimited_rows(path, ",", 1)
        for i, row in enumerate(rows):
            cells = [v.replace(" ", "") for v in _header(row)]
            if "Cp(F)" in cells and "D()" in cells:
                values = _data(rows, i + 1, [_column(cells, "Cp(F)"), _column(cells, "D()")])
                channels = {"Cp (pF)": values[:, 0] * 1e12, "D": values[:, 1]}
                break
            if len(row) >= 2:
                metadata[_clean(row[0])] = _clean(row[1])
        else:
            raise ValueError("找不到 LCR Cp(F) / D( ) 表頭。")
        if not all(metadata.get(k) for k in ("FREQ", "LEVEL", "FUNC")):
            raise ValueError("缺少 FREQ、LEVEL 或 FUNC，無法確認量測條件。")
        if metadata["FUNC"].replace(" ", "").casefold() != "cp/d":
            raise ValueError("非 Cp/D 量測模式。")
        raw = channels[settings.y_column]
        x = None
        if settings.x_column:
            raise ValueError("LCR Cp/D 格式沒有逐筆 X 欄位。")
    else:
        rows = _table(path, settings)
        start = settings.header_row
        if len(rows) < start:
            raise ValueError("找不到指定表頭。")
        header = _header(rows[start - 1])
        columns = [_column(header, settings.y_column)]
        if settings.x_column:
            columns.append(_column(header, settings.x_column))
        values = _data(rows, start, columns)
        raw = values[:, 0]
        x = values[:, 1] if settings.x_column else None
    if x is None:
        if settings.interval is None:
            x = np.arange(1, len(raw) + 1, dtype=float)
        else:
            if not math.isfinite(settings.interval) or settings.interval <= 0:
                raise ValueError("取樣間隔須大於零。")
            x = np.arange(len(raw), dtype=float) * settings.interval
    elif settings.interval is not None:
        raise ValueError("自訂 X 欄位及取樣間隔不能同時使用。")
    if not np.all(np.isfinite(x)) or np.any(np.diff(x) <= 0):
        raise ValueError("X 值必須有限且嚴格遞增。")
    raw = raw * settings.scale
    baseline = None
    baseline_count = None
    if settings.transform != "Raw":
        if settings.baseline_reference != FIRST_N:
            raise ValueError("階段基準需先讀取原始值，再執行事件分析。")
        if settings.baseline_points > len(raw):
            raise ValueError("Baseline 筆數多於數據長度。")
        baseline_count = settings.baseline_points
        baseline = float(np.mean(raw[:baseline_count]))
    y = transform_values(raw, settings.transform, baseline)
    if not all(np.all(np.isfinite(a)) for a in (raw, y, *channels.values())):
        raise ValueError("數值轉換溢位或含非有限值。")
    return Run(group, path, x, raw, y, metadata, channels, baseline, baseline_count)


def inspect_columns(path: Path, settings: Settings):
    if settings.source == "LCR":
        return list(LCR_CHANNELS)
    rows = _table(path, settings)
    if not 1 <= settings.header_row <= len(rows):
        raise ValueError("表頭列超出檔案範圍。")
    return [name for name in _header(rows[settings.header_row - 1]) if name]


def load(root: Path, groups: dict[str, list[Path]], settings: Settings,
         progress: Callable[[int, int, str], None] | None = None) -> Result:
    runs, notes = [], []
    total = sum(map(len, groups.values()))
    done = 0
    for name, paths in groups.items():
        metadata, warning = load_experiment_metadata(str(paths[0].parent))
        filenames = [p.name for p in paths]
        if warning or unhonored_excluded_samples(metadata.excluded_samples, filenames):
            raise ValueError(f"{name}: metadata 無法讀取或既有排除規則不相容；停止以避免重新納入。{warning or ''}")
        excluded = current_excluded_file_names(metadata.excluded_samples, filenames)
        group_runs = []
        for path in paths:
            if progress:
                progress(done, total, str(path.relative_to(root)))
            if path.name in excluded:
                notes.append(f"{name}/{path.name}: 依既有 metadata 排除")
            else:
                try:
                    group_runs.append(read_run(path, name, settings))
                except Exception as exc:
                    # Fail closed: no silently reduced sample count.
                    raise ValueError(f"{path.relative_to(root)}: {exc}") from exc
            done += 1
        if settings.source == "LCR":
            conditions = {tuple(r.metadata[k] for k in ("FREQ", "LEVEL", "FUNC")) for r in group_runs}
            if len(conditions) > 1:
                raise ValueError(f"{name}: 頻率、電壓或模式不同；請分組後再分析。")
        if not group_runs:
            notes.append(f"{name}: 無納入樣本")
        runs.extend(group_runs)
    if not runs:
        raise ValueError("沒有可分析的樣本。")
    if settings.source == "LCR" and len({tuple(r.metadata[k] for k in ("FREQ", "LEVEL", "FUNC")) for r in runs}) > 1:
        notes.append("不同組的 LCR 量測條件不同，跨組比較應謹慎。")
    if progress:
        progress(total, total, "完成")
    return Result(root, settings, tuple(runs), tuple(notes))


def grouped(result):
    groups = defaultdict(list)
    for run in result.runs:
        groups[run.group].append(run)
    return dict(groups)


def stats(values, axis=0):
    a = np.asarray(values, dtype=float)
    n = a.shape[axis]
    mean = np.mean(a, axis=axis)
    sd = np.std(a, axis=axis, ddof=1) if n > 1 else np.full_like(mean, np.nan)
    if np.ndim(mean) == 0:
        return float(mean), float(sd), float(sd / np.sqrt(n)), n
    return mean, sd, sd / np.sqrt(n), n


# Two-sided 95% Student-t critical values for df=1..30; asymptotic expansion above 30.
_T95 = (12.7062, 4.3027, 3.1824, 2.7764, 2.5706, 2.4469, 2.3646, 2.3060, 2.2622, 2.2281,
        2.2010, 2.1788, 2.1604, 2.1448, 2.1314, 2.1199, 2.1098, 2.1009, 2.0930, 2.0860,
        2.0796, 2.0739, 2.0687, 2.0639, 2.0595, 2.0555, 2.0518, 2.0484, 2.0452, 2.0423)


def error_width(sd, sem, n, kind):
    if kind == "SD":
        return sd
    if kind == "SEM":
        return sem
    if kind != "95% CI":
        raise ValueError("未知誤差類型。")
    if n < 2:
        return sem * np.nan
    df = n - 1
    z = 1.959963984540054
    t = _T95[df - 1] if df <= 30 else z + (z**3 + z)/(4*df) + (5*z**5 + 16*z**3 + 3*z)/(96*df**2)
    return sem * t


def pointwise(runs):
    # Exact common X values only, no interpolation or extrapolation. Constant n.
    common = runs[0].x
    for run in runs[1:]:
        common = np.intersect1d(common, run.x, assume_unique=True)
    if not len(common):
        raise ValueError("組內沒有共同 X 值；請使用相同取樣網格或改用組別統計。")
    matrix = np.vstack([run.y[np.searchsorted(run.x, common)] for run in runs])
    return common, stats(matrix)


def run_means(runs):
    return np.asarray([np.mean(run.y) for run in runs])
