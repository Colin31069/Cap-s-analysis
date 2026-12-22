"""Generic reversible three-state response analysis, independent of file format."""
from __future__ import annotations
from dataclasses import dataclass, replace
from pathlib import Path
import csv
import numpy as np

from .scientific import grouped, stats, error_width, transform_values, STAGE_1_BASELINE, FIRST_N

STAGE_ALIGNED = "Three-stage aligned"
# Keep the previous name as an API alias for existing scripts/tests.
NORMALIZED_KINDS = (STAGE_ALIGNED, "Three-stage normalized")
KINDS = (STAGE_ALIGNED, "Event 1 aligned", "Event 2 aligned", "Stage mean + error")
STAGES = ("Stage 1", "Stage 2", "Stage 3")


@dataclass(frozen=True)
class StageSettings:
    min_points: int = 8
    guard_points: int = 3
    direction: str = "Auto"
    min_snr: float = 6.0
    normalized_points: int = 51
    labels: tuple[str, str, str] = STAGES


@dataclass(frozen=True)
class Events:
    first: int  # zero-based first point in new stage
    second: int
    direction: str
    snr: float
    manual: bool = False


def validate(settings):
    if settings.min_points < 3 or settings.guard_points < 0 or settings.normalized_points < 2:
        raise ValueError("最少階段筆數至少 3，過渡排除筆數不得為負。")
    if settings.direction not in ("Auto", "Rise", "Fall") or not np.isfinite(settings.min_snr) or settings.min_snr <= 0:
        raise ValueError("事件方向或訊噪比設定不合法。")
    if len(settings.labels) != 3 or not all(s.strip() for s in settings.labels):
        raise ValueError("請提供三個階段名稱。")


def slices(n, first, second, settings, *, stable=False):
    g = settings.guard_points if stable else 0
    spans = (slice(0, first-g), slice(first+g, second-g), slice(second+g, n))
    if any(s.stop-s.start < settings.min_points for s in spans):
        raise ValueError("各階段有效筆數不足，請校正事件位置或減少過渡排除筆數。")
    return spans


def detect(values, settings=StageSettings(), override=None):
    """Locate opposite sustained changes using local median contrasts.

    Uses arbitrary amplitudes and directions; no assumed event times. Report
    estimated transition centers, not exact physical operation timestamps.
    """
    validate(settings)
    y = np.asarray(values, dtype=float)
    if y.ndim != 1 or not np.all(np.isfinite(y)):
        raise ValueError("事件參考訊號必須為一維有限數據。")
    n = len(y)
    m, h = settings.min_points, settings.guard_points
    if n < 3*m+4*h:
        raise ValueError("資料不足以辨識三個穩定階段。")
    w = min(7, m)
    # Adjacent-window medians suppress isolated one-point spikes.
    # Sliding windows are bounded by w, keeping memory linear.
    med = np.median(np.lib.stride_tricks.sliding_window_view(y, w), axis=1)
    candidates = np.arange(w, n-w+1)
    contrast = med[candidates] - med[candidates-w]
    candidates_ok = (candidates >= m+h) & (candidates <= n-m-h)
    candidates, contrast = candidates[candidates_ok], contrast[candidates_ok]
    dy = np.diff(y)
    noise = 1.4826*np.median(np.abs(dy-np.median(dy)))/np.sqrt(2)
    floor = max(float(noise), np.finfo(float).eps*max(float(np.max(np.abs(y))), np.finfo(float).tiny)*16)
    if override is not None:
        a,b=override
        if not (0<a<b<n):
            raise ValueError("人工事件位置需在資料範圍內並依序遞增。")
        stable=slices(n,a,b,settings,stable=True)
        levels=[float(np.median(y[s])) for s in stable]
        direction="Rise" if levels[1]>=levels[0] else "Fall"
        snr=min(abs(levels[1]-levels[0]),abs(levels[1]-levels[2]))/floor
        return Events(a,b,direction,snr,True)
    best = None
    for sign, direction in ((1,"Rise"),(-1,"Fall")):
        if settings.direction not in ("Auto", direction):
            continue
        # Rank distinct local maxima, including alternative boundaries if needed.
        def ranked(v):
            order=np.argsort(v)[::-1]
            chosen=[]
            for k in order:
                if v[k] <= settings.min_snr*floor/2:
                    break
                i=int(candidates[k])
                if all(abs(i-j)>=max(1,w//2) for j in chosen):
                    chosen.append(i)
                if len(chosen)>=16:
                    break
            return chosen
        firsts, seconds=ranked(sign*contrast), ranked(-sign*contrast)
        for a in firsts:
            for b in seconds:
                if b-a < m+2*h:
                    continue
                try:
                    stable=slices(n,a,b,settings,stable=True)
                except ValueError:
                    continue
                levels=np.array([np.median(y[s]) for s in stable])
                steps=sign*np.array([levels[1]-levels[0], levels[1]-levels[2]])
                dispersions=[1.4826*np.median(np.abs(y[s]-level)) for s,level in zip(stable,levels)]
                effective=max(floor,*dispersions)
                snr=float(np.min(steps)/effective)
                if snr<settings.min_snr:
                    continue
                # Strong local contrasts and clean sustained stage separation are both required.
                local=min(sign*contrast[np.searchsorted(candidates,a)], -sign*contrast[np.searchsorted(candidates,b)])
                if local < max(settings.min_snr*floor/2, .3*np.min(steps)):
                    continue
                residual=sum(float(np.mean(np.abs(y[s]-level)))/max(float(np.min(steps)),floor) for s,level in zip(stable,levels))
                score=float(local/np.min(steps) - residual)
                if best is None or score>best[0]:
                    best=(score,Events(a,b,direction,snr))
    if best is None:
        raise ValueError("找不到兩個方向相反且持續的轉折；請檢查原始曲線或提供人工事件位置。")
    estimate=best[1]
    stable=slices(n,estimate.first,estimate.second,settings,stable=True)
    levels=[float(np.median(y[s])) for s in stable]
    # Resolve the flat maximum of the median-contrast score to the measured
    # half-height crossing nearest each candidate, with short persistence.
    def refine(center, before, after):
        sign=1 if after>before else -1
        midpoint=(before+after)/2
        lo=max(1,center-w)
        hi=min(n-2,center+w)
        options=[i for i in range(lo,hi+1) if sign*(y[i-1]-midpoint)<0
                 and np.all(sign*(y[i:i+3]-midpoint)>=0)]
        return min(options,key=lambda i:abs(i-center)) if options else center
    a=refine(estimate.first,levels[0],levels[1])
    b=refine(estimate.second,levels[1],levels[2])
    try:
        slices(n,a,b,settings,stable=True)
    except ValueError:
        return estimate
    return Events(a,b,estimate.direction,estimate.snr)


def read_overrides(path):
    if not path:
        return {}
    out={}
    with Path(path).open(encoding="utf-8-sig",newline="") as f:
        for row in csv.DictReader(f):
            name=row["File"].strip().replace("\\","/")
            if name in out:
                raise ValueError(f"重複人工校正：{name}")
            out[name]=(int(row["Event 1 index"])-1,int(row["Event 2 index"])-1)
    return out


def analyze(result, settings, overrides=None):
    overrides=overrides or {}
    known={r.path.relative_to(result.root).as_posix() for r in result.runs}
    if unknown:=set(overrides)-known:
        raise ValueError("人工校正清單含未選取或不存在的檔案：" + ", ".join(sorted(unknown)))
    events={}
    failures=[]
    for r in result.runs:
        key=r.path.relative_to(result.root).as_posix()
        # Instrument mode uses Cp for both Cp and D; general tables use selected raw Y.
        ref=r.channels.get("Cp (pF)",r.raw)
        try:
            events[key]=detect(ref,settings,overrides.get(key))
        except ValueError as exc:
            failures.append(f"{key}: {exc}")
    if failures:
        raise ValueError("\n".join(failures))
    return events


def key_for(result,run):
    return run.path.relative_to(result.root).as_posix()


def apply_stage_transform(result, requested_settings, events, stage_settings):
    """Transform each run against its own baseline before interpolation/averaging."""
    runs = []
    for run in result.runs:
        baseline = count = None
        if requested_settings.transform != "Raw":
            if requested_settings.baseline_reference == STAGE_1_BASELINE:
                ev = events[key_for(result, run)]
                span = slices(len(run.raw), ev.first, ev.second, stage_settings, stable=True)[0]
                reference = run.raw[span]
            elif requested_settings.baseline_reference == FIRST_N:
                count = requested_settings.baseline_points
                if not 1 <= count <= len(run.raw):
                    raise ValueError(f"{key_for(result, run)}: Baseline 筆數無效。")
                reference = run.raw[:count]
            else:
                raise ValueError("未知基準來源。")
            count = len(reference)
            baseline = float(np.mean(reference))
        try:
            y = transform_values(run.raw, requested_settings.transform, baseline)
        except ValueError as exc:
            raise ValueError(f"{key_for(result, run)}: {exc}") from exc
        runs.append(replace(run, y=y, baseline=baseline, baseline_count=count))
    return replace(result, settings=requested_settings, runs=tuple(runs))


def stage_values(run,event,settings,values=None):
    arr=run.y if values is None else values
    return np.array([np.mean(arr[s]) for s in slices(len(arr),event.first,event.second,settings,stable=True)])


def metrics(levels):
    a,b,c=levels
    delta=b-a
    return (a,b,c,delta,(delta/a*100 if a!=0 else np.nan),(b-c)/delta*100 if delta!=0 else np.nan,c-a)


def curves(result,events,settings,kind):
    output=[]
    for group,runs in grouped(result).items():
        if kind in NORMALIZED_KINDS:
            # Interpolate solely within each measured phase; normalized X is not time.
            for phase in range(3):
                x=np.linspace(phase,phase+1,settings.normalized_points)
                ys=[]
                for r in runs:
                    ev=events[key_for(result,r)]
                    s=slices(len(r.y),ev.first,ev.second,settings)[phase]
                    y=r.y[s]
                    ys.append(np.interp(x,np.linspace(phase,phase+1,len(y)),y))
                output.append((group,phase,x,stats(ys)))
        elif kind in ("Event 1 aligned","Event 2 aligned"):
            first=kind=="Event 1 aligned"
            evs=[events[key_for(result,r)] for r in runs]
            before=min(e.first if first else e.second-e.first for e in evs)
            after=min(e.second-e.first if first else len(r.y)-e.second for r,e in zip(runs,evs))
            x=np.arange(-before,after,dtype=float)
            if result.settings.interval is not None:
                x*=result.settings.interval
            ys=[]
            for r,e in zip(runs,evs):
                center=e.first if first else e.second
                ys.append(r.y[center-before:center+after])
            output.append((group,0,x,stats(ys)))
        else:
            mat=[stage_values(r,events[key_for(result,r)],settings) for r in runs]
            output.append((group,0,np.arange(3),stats(mat)))
    return output
