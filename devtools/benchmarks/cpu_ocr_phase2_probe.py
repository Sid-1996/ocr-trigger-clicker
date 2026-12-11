r"""CPU OCR 第二階段唯讀剖析 Probe（2026-12-10）。

只量測、不修改正式產品程式碼。所有 monkeypatch 只存在於本行程。
結果寫入新的 `devtools/benchmarks/cpu_ocr_phase2_<tag>.json`，不覆蓋既有檔案。

Sections:
  init       — init_engine() 建構次數、singleton guard、reset/lazy init、省電模式
  cache      — _ocr_crop 的冷 miss / 同幀重複 / 跨幀相同 / 跨幀變動
  workflow   — 65 規則 sim_task（lazy init，記錄首幀 / 第二幀 / 穩態、cache hit）
  wf_stage   — 同工作流 5 幀，包 det/rec 分段 wrapper 量測佔比
  pipeline   — 不同 ROI 尺寸的 recognize 分段（load/pre/det/crop/rec/post）

Usage:
    uv run python devtools/benchmarks/cpu_ocr_phase2_probe.py --tag before --sections init
    uv run python devtools/benchmarks/cpu_ocr_phase2_probe.py --tag after
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT, _ROOT / "tests", _ROOT / "devtools" / "benchmarks"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cv2  # noqa: E402
import numpy as np  # noqa: E402

from _loader import load_sibling  # noqa: E402

ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
ml_mod = load_sibling("main_loop", "core/05_main_loop.py")


# --------------------------------------------------------------------------- helpers
def _pct(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stats(vals_ms):
    v = sorted(float(x) for x in vals_ms if x is not None)
    if not v:
        return {"n": 0}
    return {
        "n": len(v),
        "min": round(v[0], 3),
        "avg": round(sum(v) / len(v), 3),
        "p50": round(_pct(v, 0.5), 3),
        "p95": round(_pct(v, 0.95), 3),
        "max": round(v[-1], 3),
        "stdev": round(statistics.pstdev(v), 3) if len(v) > 1 else 0.0,
    }


def _meta():
    def sh(cmd):
        try:
            return subprocess.check_output(
                cmd, cwd=_ROOT, text=True, stderr=subprocess.STDOUT, encoding="utf-8"
            ).strip()
        except Exception as exc:
            return f"error: {exc}"

    from importlib.metadata import version

    deps = {}
    for k in ("rapidocr-onnxruntime", "onnxruntime", "opencv-python", "numpy"):
        try:
            deps[k] = version(k)
        except Exception:
            pass
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "branch": sh(["git", "branch", "--show-current"]),
        "head": sh(["git", "rev-parse", "HEAD"]),
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cpu_name": sh(
            ["pwsh", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"]
        ),
        "logical_cpus": os.cpu_count(),
        "deps": deps,
        "power_save": _power_save(),
    }


def _power_save():
    try:
        from core.run_config import get_config_power_save

        return get_config_power_save()
    except Exception as exc:
        return f"error: {exc}"


def section(name):
    print("\n" + "=" * 76, flush=True)
    print(name, flush=True)
    print("=" * 76, flush=True)


def _recognize_prod(img):
    return ocr.recognize(img, preprocess=False, max_side_len=0, min_confidence=0.25)


def _clean_engine():
    """確保 _engine 是直接由真 RapidOCR 建立的乾淨實例（不帶 Counting wrapper）。"""
    ocr._engine = None
    ocr.init_engine()


# --------------------------------------------------------------------------- A: init
def bench_init():
    section("A. init_engine：建構次數 / guard / reset-lazy / 省電")
    real_cls = ocr.RapidOCR
    log = []

    class CountingRapidOCR:
        def __init__(self, *a, **kw):
            t0 = time.perf_counter_ns()
            self._inner = real_cls(*a, **kw)
            log.append((time.perf_counter_ns() - t0) / 1e6)

        def __call__(self, *a, **kw):
            return self._inner(*a, **kw)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    ocr.RapidOCR = CountingRapidOCR
    try:
        ocr._engine = None
        t0 = time.perf_counter_ns()
        ocr.init_engine()
        total_ms = (time.perf_counter_ns() - t0) / 1e6
    finally:
        ocr.RapidOCR = real_cls

    t0 = time.perf_counter_ns()
    ocr.init_engine()  # singleton guard
    guarded_ms = (time.perf_counter_ns() - t0) / 1e6

    # reset → lazy init（走 _run_engine 的 _engine_lock → init_engine）
    lazy_log = []
    ocr.RapidOCR = CountingRapidOCR

    class Counting2(CountingRapidOCR):
        def __init__(self, *a, **kw):
            t0 = time.perf_counter_ns()
            self._inner = real_cls(*a, **kw)
            lazy_log.append((time.perf_counter_ns() - t0) / 1e6)

    ocr.RapidOCR = Counting2
    try:
        ocr.reset_engine()
        tiny = np.full((32, 32, 3), 255, dtype=np.uint8)
        t0 = time.perf_counter_ns()
        ocr._run_engine(tiny, False)
        lazy_ms = (time.perf_counter_ns() - t0) / 1e6
    finally:
        ocr.RapidOCR = real_cls

    res = {
        "init_engine_total_ms": round(total_ms, 3),
        "rapidocr_constructions": len(log),
        "construction_ms_each": [round(x, 3) for x in log],
        "duplicate_waste_ms": round(sum(log[1:]), 3) if len(log) > 1 else 0.0,
        "guarded_call_ms": round(guarded_ms, 6),
        "reset_lazy_constructions": len(lazy_log),
        "reset_lazy_ms": round(lazy_ms, 3),
        "note": "lazy 走 _run_engine 的 _engine_lock；5 次失敗重啟亦呼叫 init_engine（靜態確認）。",
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return res


# --------------------------------------------------------------------------- B: cache
def bench_cache():
    section("B. _ocr_crop cache：冷 miss / 同幀 / 跨幀相同 / 跨幀變動（600x400）")
    from conftest import make_main_loop

    ml = make_main_loop()
    base = cv2.imread(str(_ROOT / "tests" / "data" / "test.png"))
    rect = (500, 300, 600, 400)  # 全圖座標：_ocr_crop 接收全圖，而非已裁剪的圖

    def _run(clear_frame, clear_xframe=False, mutate=False):
        if clear_frame:
            ml._frame_ocr_cache.clear()
        if clear_xframe:
            ml._xframe_ocr_cache.clear()
        ml._frame_ocr_profile = {
            "calls": 0,
            "ms": 0.0,
            "pixels": 0,
            "max_pixels": 0,
            "max_rect": (),
        }
        ml._ocr_cache_hits = 0
        img = base.copy()
        if mutate:
            img[310, 510, 0] = np.uint8((int(img[310, 510, 0]) + 1) % 256)
        t0 = time.perf_counter_ns()
        ml._ocr_crop(img, *rect)
        dt = (time.perf_counter_ns() - t0) / 1e6
        return dt, ml._frame_ocr_profile["calls"], ml._ocr_cache_hits

    cases = {}
    # 1) 冷 miss：先清全部
    trials = []
    for _ in range(8):
        ml._xframe_ocr_cache.clear()
        trials.append(_run(True))
    cases["cold_miss"] = {
        "ms": stats([t[0] for t in trials]),
        "ocr_calls": round(statistics.mean(t[1] for t in trials), 2),
        "cache_hits": round(statistics.mean(t[2] for t in trials), 2),
    }
    # 2) 同幀重複：先建立一筆，再量第二次
    trials = []
    for _ in range(8):
        ml._xframe_ocr_cache.clear()
        _run(True)  # 建立
        trials.append(_run(False))
    cases["same_frame_repeat"] = {
        "ms": stats([t[0] for t in trials]),
        "ocr_calls": round(statistics.mean(t[1] for t in trials), 2),
        "cache_hits": round(statistics.mean(t[2] for t in trials), 2),
    }
    # 3) 跨幀像素相同：清 frame cache，保留 xframe
    trials = []
    for _ in range(8):
        _run(True)  # 建立 xframe entry
        trials.append(_run(True))
    cases["cross_frame_identical"] = {
        "ms": stats([t[0] for t in trials]),
        "ocr_calls": round(statistics.mean(t[1] for t in trials), 2),
        "cache_hits": round(statistics.mean(t[2] for t in trials), 2),
    }
    # 4) 跨幀像素變動
    trials = []
    for _ in range(8):
        _run(True)  # 建立
        trials.append(_run(True, mutate=True))
    cases["cross_frame_changed"] = {
        "ms": stats([t[0] for t in trials]),
        "ocr_calls": round(statistics.mean(t[1] for t in trials), 2),
        "cache_hits": round(statistics.mean(t[2] for t in trials), 2),
    }
    for name, v in cases.items():
        print(f"  {name}: {v['ms']['avg']}ms avg, OCR={v['ocr_calls']}, hits={v['cache_hits']}")
    return cases


# --------------------------------------------------------------------------- C: workflow
def _roi_distribution(task_path):
    d = json.loads(Path(task_path).read_text(encoding="utf-8"))
    cw, ch = d.get("capture_size", [1920, 1080])
    sizes = []
    for r in d.get("rules", []):
        for s in r.get("steps", []):
            if s.get("type") not in ("detect", "compare"):
                continue
            roi = s.get("params", {}).get("roi", {})
            w = round(roi.get("w", 0) * cw)
            h = round(roi.get("h", 0) * ch)
            if w > 0 and h > 0:
                sizes.append((w, h, w * h))
    areas = sorted(x[2] for x in sizes)
    return {
        "capture_size": [cw, ch],
        "ratio_coords": d.get("ratio_coords"),
        "steps": len(sizes),
        "min_wh": [min(x[0] for x in sizes), min(x[1] for x in sizes)],
        "max_wh": [max(x[0] for x in sizes), max(x[1] for x in sizes)],
        "median_area_px": areas[len(areas) // 2],
        "all_bounded": all(
            not (
                s.get("params", {}).get("roi", {}).get("x") == 0
                and s.get("params", {}).get("roi", {}).get("w") == 0
            )
            for r in d.get("rules", [])
            for s in r.get("steps", [])
            if s.get("type") in ("detect", "compare")
        ),
        "size_hist": dict(Counter(f"{w}x{h}" for w, h, _ in sizes).most_common(10)),
    }


def _make_workflow(task_path, seed, frames, stage=False):
    from data_frames import CORE_FRAMES

    from sim_task import _build_loop, _load_frame

    counts: dict = {}
    rule_stats: dict = {}
    ml, _ = _build_loop(Path(task_path), counts, rule_stats)
    active = [g.id for g in ml._groups if g.enabled]
    ml.set_active_groups(active)

    images = {name: _load_frame(_ROOT / "tests" / "data", name) for name in CORE_FRAMES}
    rect = {
        "x": 0,
        "y": 0,
        "w": images[CORE_FRAMES[0]].shape[1],
        "h": images[CORE_FRAMES[0]].shape[0],
    }
    rng = random.Random(seed)
    sequence = [rng.choice(CORE_FRAMES) for _ in range(frames)]

    frame_ms, ocr_calls, ocr_ms, hits = [], [], [], []
    for name in sequence:
        ml._ocr_cache_hits = 0
        t0 = time.perf_counter_ns()
        ml._process_rules(images[name], dict(rect))
        frame_ms.append((time.perf_counter_ns() - t0) / 1e6)
        p = getattr(ml, "_frame_ocr_profile", None) or {"calls": 0, "ms": 0.0}
        ocr_calls.append(p["calls"])
        ocr_ms.append(p["ms"])
        hits.append(ml._ocr_cache_hits)

    return {
        "frames": frames,
        "seed": seed,
        "frame_ms": [round(x, 1) for x in frame_ms],
        "frame_ms_stats": stats(frame_ms),
        "first_frame_ms": round(frame_ms[0], 1),
        "second_frame_ms": round(frame_ms[1], 1) if len(frame_ms) > 1 else None,
        "steady_frames_3plus_ms": stats(frame_ms[2:]),
        "ocr_calls": ocr_calls,
        "ocr_calls_per_frame": round(sum(ocr_calls) / len(ocr_calls), 2),
        "ocr_ms_per_frame": round(sum(ocr_ms) / len(ocr_ms), 1),
        "cache_hits_per_frame": round(sum(hits) / len(hits), 2),
        "actions": dict(counts),
    }


def bench_workflow():
    section("C. 65 規則工作流（seed 1, 40 幀, lazy init）")
    task = _ROOT / "tests" / "data" / "fixture_task.json"
    res = _make_workflow(task, 1, 40)
    res["roi_distribution"] = _roi_distribution(task)
    print(
        f"  frame avg={res['frame_ms_stats']['avg']} p50={res['frame_ms_stats']['p50']} "
        f"p95={res['frame_ms_stats']['p95']} | 首幀={res['first_frame_ms']} "
        f"第二幀={res['second_frame_ms']} | OCR={res['ocr_calls_per_frame']}/frame "
        f"| cache hit={res['cache_hits_per_frame']}/frame"
    )
    print("  ROI:", json.dumps(res["roi_distribution"], ensure_ascii=False))
    return res


def bench_wf_stage():
    section("D. 工作流分段（5 幀，包 det/rec wrapper，僅供佔比參考）")
    task = _ROOT / "tests" / "data" / "fixture_task.json"
    eng = ocr._engine
    store = {"det": [], "rec": []}

    class TimedCallable:
        def __init__(self, inner, key):
            object.__setattr__(self, "_inner", inner)
            object.__setattr__(self, "_key", key)

        def __call__(self, *a, **kw):
            t0 = time.perf_counter_ns()
            try:
                return self._inner(*a, **kw)
            finally:
                store[self._key].append((time.perf_counter_ns() - t0) / 1e6)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    orig_det, orig_rec = eng.text_det, eng.text_rec
    orig_auto_det = eng.auto_text_det
    eng.text_det = TimedCallable(orig_det, "det")
    eng.text_rec = TimedCallable(orig_rec, "rec")

    def _timed_auto_det(*a, **kw):
        t0 = time.perf_counter_ns()
        try:
            return orig_auto_det(*a, **kw)
        finally:
            store["det"].append((time.perf_counter_ns() - t0) / 1e6)

    # 避免 text_det 與 auto_text_det 重複計時：只包 text_det，auto_text_det 保持原狀
    try:
        res = _make_workflow(task, 1, 5)
    finally:
        eng.text_det, eng.text_rec = orig_det, orig_rec
        eng.auto_text_det = orig_auto_det

    # 每幀 det/rec 平均：除以幀數（rec 可能多列，故同時給 total）
    n = res["frames"]
    out = {
        "frames": n,
        "det_total_ms_per_frame": round(sum(store["det"]) / n, 1),
        "rec_total_ms_per_frame": round(sum(store["rec"]) / n, 1),
        "det_calls": len(store["det"]),
        "rec_calls": len(store["rec"]),
        "frame_ms_avg": res["frame_ms_stats"]["avg"],
        "ocr_ms_per_frame": res["ocr_ms_per_frame"],
        "note": "wrapper 為本行程 monkeypatch；det/rec 呼叫次數含 ONNX 每列 rec。",
    }
    print("  " + json.dumps(out, ensure_ascii=False))
    return out


# --------------------------------------------------------------------------- E: pipeline
def _wrap_method(obj, name, store):
    orig = getattr(obj, name)

    def wrapper(*a, **kw):
        t0 = time.perf_counter_ns()
        try:
            return orig(*a, **kw)
        finally:
            store.setdefault(name, []).append((time.perf_counter_ns() - t0) / 1e6)

    setattr(obj, name, wrapper)
    return orig


def bench_pipeline():
    section("E. 不同 ROI 尺寸的 recognize 分段（正式參數，preprocess=False）")
    eng = ocr._engine
    stage_names = (
        "load_img",
        "preprocess",
        "maybe_add_letterbox",
        "auto_text_det",
        "get_crop_img_list",
        "get_final_res",
    )
    store: dict[str, list[float]] = {}
    originals = {name: _wrap_method(eng, name, store) for name in stage_names}

    orig_rec = eng.text_rec

    class TimedRec:
        def __init__(self, inner):
            object.__setattr__(self, "_inner", inner)

        def __call__(self, *a, **kw):
            t0 = time.perf_counter_ns()
            try:
                return self._inner(*a, **kw)
            finally:
                store.setdefault("text_rec", []).append((time.perf_counter_ns() - t0) / 1e6)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    eng.text_rec = TimedRec(orig_rec)

    base = cv2.imread(str(_ROOT / "tests" / "data" / "test.png"))
    cases = (
        ("100x50", 400, 200, 500, 250, 20),
        ("200x100", 400, 200, 600, 300, 20),
        ("400x200", 400, 200, 800, 400, 14),
        ("600x400", 500, 300, 1100, 700, 12),
        ("1280x720", 200, 100, 1480, 820, 6),
        ("1920x1080", 0, 0, 1920, 1080, 5),
    )
    res = {}
    try:
        for label, x1, y1, x2, y2, n in cases:
            crop = np.ascontiguousarray(base[y1:y2, x1:x2])
            _recognize_prod(crop)  # warm
            gc.collect()
            for key in store:
                store[key].clear()
            times_ms, boxes = [], []
            for _ in range(n):
                t0 = time.perf_counter_ns()
                out = _recognize_prod(crop)
                times_ms.append((time.perf_counter_ns() - t0) / 1e6)
                boxes.append(len(out))
            snap = {k: round(sum(v), 2) for k, v in store.items()}  # 總耗時（n 次），兩位小數
            res[label] = {
                "pixels": int(crop.shape[0]) * int(crop.shape[1]),
                "recognize": stats(times_ms),
                "boxes_avg": round(sum(boxes) / len(boxes), 2),
                "stage_total_ms": snap,
                "stage_avg_ms_per_call": {k: round(v / n, 3) for k, v in snap.items()},
            }
            print(
                f"  {label}: avg={res[label]['recognize']['avg']}ms "
                f"p50={res[label]['recognize']['p50']} boxes={res[label]['boxes_avg']}"
            )
    finally:
        for name, orig in originals.items():
            setattr(eng, name, orig)
        eng.text_rec = orig_rec

    return res


# --------------------------------------------------------------------------- main
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", default="after", help="結果檔後綴（before / after）")
    parser.add_argument(
        "--sections",
        default="init,cache,workflow,wf_stage,pipeline",
        help="逗號分隔，預設全部",
    )
    args = parser.parse_args()

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    wanted = {x.strip() for x in args.sections.split(",") if x.strip()}
    out = {"meta": _meta(), "sections": {}}

    if "init" in wanted:
        out["sections"]["init"] = bench_init()
        _clean_engine()

    if "cache" in wanted:
        if ocr._engine is None:
            _clean_engine()
        out["sections"]["cache"] = bench_cache()

    if "workflow" in wanted:
        if ocr._engine is None:
            _clean_engine()
        out["sections"]["workflow"] = bench_workflow()

    if "wf_stage" in wanted:
        if ocr._engine is None:
            _clean_engine()
        out["sections"]["wf_stage"] = bench_wf_stage()

    if "pipeline" in wanted:
        if ocr._engine is None:
            _clean_engine()
        out["sections"]["pipeline"] = bench_pipeline()

    dest = _ROOT / "devtools" / "benchmarks" / f"cpu_ocr_phase2_{args.tag}.json"
    dest.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n結果已寫入 {dest}")


if __name__ == "__main__":
    main()
