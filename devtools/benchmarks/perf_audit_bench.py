r"""效能最佳化審計 Benchmark（唯讀 / READ-ONLY）。

本腳本只量測，不修改正式產品程式碼、不 commit、不 push。
所有 monkeypatch 只存在於本行程內，用來「計數 / 計時」正式模組，不改其行為。

Usage:
    cd C:\Code play first\ocr-trigger-clicker
    uv run python devtools/benchmarks/perf_audit_bench.py

Output:
    devtools/benchmarks/perf_audit_bench_results.json （本腳本自己的結果檔，可安全重建）
"""

from __future__ import annotations

import gc
import json
import os
import platform
import statistics
import subprocess
import sys
import time
from collections import OrderedDict
from datetime import datetime
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[2]
for _p in (_ROOT, _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import cv2  # noqa: E402
import numpy as np  # noqa: E402


# --------------------------------------------------------------------------- helpers
def _pct(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stats(ns_samples):
    ms = sorted(n / 1_000_000.0 for n in ns_samples if n is not None)
    if not ms:
        return {"n": 0}
    return {
        "n": len(ms),
        "min": round(ms[0], 3),
        "avg": round(sum(ms) / len(ms), 3),
        "p50": round(_pct(ms, 0.5), 3),
        "p95": round(_pct(ms, 0.95), 3),
        "p99": round(_pct(ms, 0.99), 3),
        "max": round(ms[-1], 3),
        "stdev": round(statistics.pstdev(ms), 3) if len(ms) > 1 else 0.0,
    }


def timed(fn, n, warmup=0):
    for _ in range(warmup):
        fn()
    gc.collect()
    out = []
    for _ in range(n):
        t0 = time.perf_counter_ns()
        fn()
        out.append(time.perf_counter_ns() - t0)
    return out


def section(name):
    print("\n" + "=" * 76, flush=True)
    print(name, flush=True)
    print("=" * 76, flush=True)


# --------------------------------------------------------------------------- meta
def meta():
    def sh(cmd):
        try:
            return subprocess.check_output(
                cmd, cwd=_ROOT, text=True, stderr=subprocess.STDOUT, encoding="utf-8"
            ).strip()
        except Exception as exc:
            return f"error: {exc}"

    from importlib.metadata import version

    deps = {}
    for k in (
        "opencv-python",
        "numpy",
        "mss",
        "rapidocr-onnxruntime",
        "onnxruntime",
        "PyQt6",
        "dxcam",
    ):
        try:
            deps[k] = version(k)
        except Exception:
            pass
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "branch": sh(["git", "branch", "--show-current"]),
        "head": sh(["git", "rev-parse", "HEAD"]),
        "worktree_dirty": bool(sh(["git", "status", "--short"])),
        "python": sys.version,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_name": sh(
            ["pwsh", "-NoProfile", "-Command", "(Get-CimInstance Win32_Processor).Name"]
        ),
        "logical_cpus": os.cpu_count(),
        "deps": deps,
        "image": str(_ROOT / "tests" / "data" / "test.png"),
    }


# --------------------------------------------------------------------------- A: OCR init
def bench_ocr_init(ocr):
    section("A. OCR cold start / engine init (double-construction detection)")
    real_cls = ocr.RapidOCR
    log = []

    class CountingRapidOCR:
        def __init__(self, *a, **kw):
            t0 = time.perf_counter_ns()
            self._inner = real_cls(*a, **kw)
            log.append(time.perf_counter_ns() - t0)

        def __call__(self, *a, **kw):
            return self._inner(*a, **kw)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    ocr.RapidOCR = CountingRapidOCR
    try:
        ocr._engine = None
        t0 = time.perf_counter_ns()
        ocr.init_engine()
        total_ns = time.perf_counter_ns() - t0
    finally:
        ocr.RapidOCR = real_cls

    t0 = time.perf_counter_ns()
    ocr.init_engine()  # singleton guard: should be a no-op
    guarded_ns = time.perf_counter_ns() - t0

    import onnxruntime

    res = {
        "init_engine_total_ms": round(total_ns / 1e6, 3),
        "rapidocr_constructions": len(log),
        "construction_ms_each": [round(n / 1e6, 3) for n in log],
        "duplicate_waste_ms": round(log[1] / 1e6, 3) if len(log) > 1 else 0.0,
        "init_engine_guarded_call_ms": round(guarded_ns / 1e6, 6),
        "onnx_available_providers": onnxruntime.get_available_providers(),
        "kwargs_provider_requested": ["DmlExecutionProvider", "CPUExecutionProvider"],
        "note": "DML requested in kwargs but provider list shows whether it is actually available.",
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return res


# --------------------------------------------------------------------------- B: OCR frames
def _recognize_prod(ocr, img):
    return ocr.recognize(img, preprocess=False, max_side_len=0, min_confidence=0.25)


def bench_ocr_full_frames(ocr, base):
    section("B. OCR full frame at 1280x720 / 1600x900 / 1920x1080 (production params)")
    res = {}
    for w, h, n in ((1280, 720, 8), (1600, 900, 7), (1920, 1080, 6)):
        img = cv2.resize(base, (w, h), interpolation=cv2.INTER_AREA)
        _recognize_prod(ocr, img)  # warm
        s = stats(timed(lambda: _recognize_prod(ocr, img), n))
        res[f"{w}x{h}"] = s
        print(
            f"  full {w}x{h}: avg={s['avg']} p50={s['p50']} p95={s['p95']} p99={s['p99']} n={s['n']}"
        )
    return res


def bench_ocr_rois(ocr, base):
    section("C. OCR ROI at different areas (production params)")
    res = {}
    h, w = base.shape[:2]
    for label, x1, y1, x2, y2, n in (
        ("200x100", 400, 200, 600, 300, 20),
        ("600x400", 500, 300, 1100, 700, 12),
        ("1280x720", 200, 100, 1480, 820, 6),
    ):
        x2, y2 = min(x2, w), min(y2, h)
        crop = base[y1:y2, x1:x2].copy()
        if crop.size == 0:
            continue
        _recognize_prod(ocr, crop)
        s = stats(timed(lambda: _recognize_prod(ocr, crop), n))
        res[label] = s
        print(
            f"  ROI {label}: avg={s['avg']} p50={s['p50']} p95={s['p95']} p99={s['p99']} n={s['n']}"
        )
    return res


def bench_prepare_image(ocr, base):
    section("D. _prepare_image cost (preprocess=False vs True)")
    small = base[200:300, 400:600].copy()
    full = base.copy()
    res = {}
    for label, img in (("ROI 200x100", small), ("full 1920x1080", full)):
        s0 = stats(timed(lambda: ocr._prepare_image(img, 0, False), 200))
        s1 = stats(
            timed(lambda: ocr._prepare_image(img, 0, True), 100 if label.startswith("ROI") else 10)
        )
        res[label] = {"preprocess_false_ms": s0, "preprocess_true_ms": s1}
        print(f"  {label}: preprocess=False avg={s0['avg']}ms, preprocess=True avg={s1['avg']}ms")
    return res


def bench_executor_overhead(ocr, base):
    section("E. ThreadPoolExecutor(max_workers=1) submit/wait overhead vs direct engine call")
    crop = base[300:700, 500:1100].copy()
    _recognize_prod(ocr, crop)
    s_recognize = stats(timed(lambda: _recognize_prod(ocr, crop), 12))
    s_direct = stats(timed(lambda: ocr._run_engine(crop, False), 12))  # holds _engine_lock itself
    res = {
        "recognize_via_executor_ms": s_recognize,
        "direct_engine_call_ms": s_direct,
        "executor_overhead_ms_est": round(s_recognize["avg"] - s_direct["avg"], 3),
        "note": "recognize() submits to a max_workers=1 executor and waits; direct call skips queue.",
    }
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return res


def bench_static_vs_changing(ocr, base):
    section("F. Static vs continuously-changing frames (OCR engine level, no cache involved)")
    crop = base[300:700, 500:1100].copy()
    changed = [cv2.add(crop, np.full_like(crop, int(i % 5))) for i in range(12)]
    _recognize_prod(ocr, crop)
    s_static = stats(timed(lambda: _recognize_prod(ocr, crop), 12))
    idx = {"i": 0}

    def next_changed():
        img = changed[idx["i"] % len(changed)]
        idx["i"] += 1
        return _recognize_prod(ocr, img)

    s_change = stats(timed(next_changed, 12))
    res = {"static_ms": s_static, "changing_ms": s_change}
    print(f"  static avg={s_static['avg']}ms; changing avg={s_change['avg']}ms")
    return res


# --------------------------------------------------------------------------- G: OCR cache
def _fake_loop(ml_mod):
    sys.path.insert(0, str(_ROOT / "tests"))
    from conftest import make_main_loop

    ml = make_main_loop()
    ml._frame_ocr_cache = {}
    ml._xframe_ocr_cache = OrderedDict()
    ml._xframe_ocr_cache_max = 64
    ml._ocr_cache_hits = 0
    ml._frame_ocr_profile = {"calls": 0, "ms": 0.0, "pixels": 0, "max_pixels": 0, "max_rect": None}
    return ml


def bench_crop_hash(ml_mod, base):
    section("G. _crop_hash cost and OCR cache hit/miss (real MainLoop methods)")
    crop_hash = ml_mod._crop_hash
    res = {}
    for label, crop in (
        ("200x100", base[200:300, 400:600]),
        ("600x400", base[300:700, 500:1100]),
        ("1920x1080", base),
    ):
        arr = np.ascontiguousarray(crop)
        s = stats(timed(lambda: crop_hash(arr), 100 if label != "1920x1080" else 30))
        res[f"crop_hash_{label}_ms"] = s
        print(f"  _crop_hash {label}: avg={s['avg']}ms p95={s['p95']}ms")

    ml = _fake_loop(ml_mod)
    ocr_crop = ml_mod.MainLoop._ocr_crop
    rect = (500, 300, 600, 400)

    def rec():
        return ml._frame_ocr_profile

    # frame 1: cold miss
    ml._frame_ocr_cache.clear()
    ml._xframe_ocr_cache.clear()
    rec()["calls"] = 0
    t0 = time.perf_counter_ns()
    ocr_crop(ml, base, *rect)
    cold_ns = time.perf_counter_ns() - t0
    cold_calls = rec()["calls"]

    # same frame: intra-frame hit
    t0 = time.perf_counter_ns()
    ocr_crop(ml, base, *rect)
    intra_ns = time.perf_counter_ns() - t0
    intra_calls = rec()["calls"] - cold_calls

    # next frame, identical pixels: cross-frame hash hit
    ml._frame_ocr_cache.clear()
    t0 = time.perf_counter_ns()
    ocr_crop(ml, base, *rect)
    xframe_ns = time.perf_counter_ns() - t0
    xframe_calls = rec()["calls"] - cold_calls - intra_calls

    # next frame, changed pixels: hash miss -> full OCR again
    ml._frame_ocr_cache.clear()
    changed = cv2.add(base, np.full_like(base, 3))
    t0 = time.perf_counter_ns()
    ocr_crop(ml, changed, *rect)
    changed_ns = time.perf_counter_ns() - t0
    changed_calls = rec()["calls"] - cold_calls - intra_calls - xframe_calls

    res["ocr_crop_scenario"] = {
        "cold_ms": round(cold_ns / 1e6, 3),
        "cold_ocr_calls": cold_calls,
        "intraframe_hit_ms": round(intra_ns / 1e6, 3),
        "intraframe_ocr_calls": intra_calls,
        "crossframe_hash_hit_ms": round(xframe_ns / 1e6, 3),
        "crossframe_ocr_calls": xframe_calls,
        "changed_pixel_miss_ms": round(changed_ns / 1e6, 3),
        "changed_pixel_ocr_calls": changed_calls,
    }
    print("  ocr_crop scenario: " + json.dumps(res["ocr_crop_scenario"], ensure_ascii=False))
    return res


# --------------------------------------------------------------------------- H: rule count
def bench_rule_counts(ml_mod, base):
    section("H. Synthetic N detect-rule workload (N=10/20/50/80, all-miss vs all-hit)")
    ocr_crop = ml_mod.MainLoop._ocr_crop
    h, w = base.shape[:2]
    rois = []
    for y in range(0, h - 100, 110):
        for x in range(0, w - 200, 210):
            rois.append((x, y, 200, 100))
    res = {}
    for n in (10, 20, 50, 80):
        chosen = rois[:n]
        # all-miss: fresh frame each rule, clear both caches
        ml = _fake_loop(ml_mod)
        t0 = time.perf_counter_ns()
        for i, r in enumerate(chosen):
            ml._frame_ocr_cache.clear()
            ml._xframe_ocr_cache.clear()
            img = cv2.add(base, np.full_like(base, i % 4))
            ocr_crop(ml, img, *r)
        miss_ms = (time.perf_counter_ns() - t0) / 1e6

        # all-hit: same rect, fresh frame each time, cross-frame cache retained
        ml = _fake_loop(ml_mod)
        calls_before = ml._frame_ocr_profile["calls"]
        t0 = time.perf_counter_ns()
        for i in range(n):
            ml._frame_ocr_cache.clear()
            ocr_crop(ml, base, *chosen[0])
        hit_ms = (time.perf_counter_ns() - t0) / 1e6
        hit_calls = ml._frame_ocr_profile["calls"] - calls_before

        res[str(n)] = {
            "all_miss_ms": round(miss_ms, 3),
            "all_miss_ms_per_rule": round(miss_ms / n, 3),
            "all_hit_ms": round(hit_ms, 3),
            "all_hit_ms_per_rule": round(hit_ms / n, 3),
            "all_hit_extra_ocr_calls": hit_calls,
        }
        print(
            f"  N={n}: all-miss {miss_ms:.1f}ms ({miss_ms / n:.2f}/rule), "
            f"all-hit {hit_ms:.1f}ms ({hit_ms / n:.2f}/rule, extra ocr={hit_calls})"
        )
    return res


# --------------------------------------------------------------------------- I: template
def bench_template(ocr_mod, tm, base):
    section("I. Template matching (5-candidate inheritance vs 13-scale legacy; ROI area)")
    img_to_b64 = tm.img_to_b64
    tpl = base[320:360, 520:580].copy()
    data = img_to_b64(tpl)
    res = {}
    for label, roi, inherit in (
        ("ROI600x400_5cand", {"x": 500, "y": 300, "w": 600, "h": 400}, True),
        ("full_5cand", None, True),
        ("ROI600x400_13scale", {"x": 500, "y": 300, "w": 600, "h": 400}, False),
    ):
        kw = {}
        if inherit:
            kw["capture_size"] = list(base.shape[1::-1])
            kw["current_size"] = list(base.shape[1::-1])

        def fn():
            return tm.match_template(
                base,
                "",
                roi=roi,
                threshold=0.8,
                max_results=5,
                template_data=data,
                return_best=False,
                **kw,
            )

        try:
            fn()
            s = stats(timed(fn, 5))
            res[label] = s
            print(f"  {label}: avg={s['avg']}ms p95={s['p95']}ms")
        except Exception as exc:
            res[label] = {"error": str(exc)}
            print(f"  {label}: ERROR {exc}")
    return res


# --------------------------------------------------------------------------- J: capture
def bench_capture(cap, ss):
    section("J. Capture pipeline (foreground mss / background PrintWindow)")
    res = {}
    try:
        import pygetwindow as gw

        wins = [
            x for x in gw.getWindowsWithTitle("") if x.visible and x.width > 100 and x.height > 100
        ]
        if not wins:
            res["status"] = "no suitable visible window; capture benchmarks skipped"
            print("  " + res["status"])
            return res
        win = wins[0]
        title = win.title
        rect = {"x": win.left, "y": win.top, "w": win.width, "h": win.height}
        hwnd = win._hWnd
        res["window"] = {"title": title, "rect": rect, "hwnd": hwnd}
        print(f"  window: {title!r} {rect}")

        fg = timed(lambda: cap.capture_frame("pynput", title, hwnd, rect), 12, warmup=2)
        res["foreground_pynput_ms"] = stats(fg)
        print(f"  foreground pynput: avg={res['foreground_pynput_ms']['avg']}ms")

        bg = timed(lambda: cap.capture_frame("frida", title, hwnd), 12, warmup=2)
        res["background_frida_ms"] = stats(bg)
        print(f"  background frida(PrintWindow): avg={res['background_frida_ms']['avg']}ms")
    except Exception as exc:
        res["error"] = f"{type(exc).__name__}: {exc}"
        print("  capture ERROR: " + res["error"])
    return res


# --------------------------------------------------------------------------- K: GUI GIL
def bench_gui_gil(ocr):
    section("K. Synthetic GUI GIL contention (offscreen Qt, NOT a real GUI/game benchmark)")
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    crop = np.full((600, 400, 3), 120, dtype=np.uint8)
    _recognize_prod(ocr, crop)

    state = {"busy": False, "stop": False}

    def gui_work():
        # simulate the known anti-pattern: rebuild a big Python structure on GUI thread
        if state["busy"]:
            _ = [{"text": str(i), "flags": i % 3} for i in range(20000)]

    from PyQt6.QtCore import QTimer

    timer = QTimer()
    timer.timeout.connect(gui_work)
    timer.start(5)

    samples = {"idle": [], "busy": []}
    for mode in ("idle", "busy"):
        state["busy"] = mode == "busy"
        for _ in range(8):
            app.processEvents()
            t0 = time.perf_counter_ns()
            _recognize_prod(ocr, crop)
            samples[mode].append(time.perf_counter_ns() - t0)
            app.processEvents()
    timer.stop()

    res = {
        "idle_ms": stats(samples["idle"]),
        "gui_busy_ms": stats(samples["busy"]),
        "note": "Synthetic offscreen Qt timer doing list rebuilds; not real game GUI. "
        "If GIL-bound, GUI busy should inflate OCR wall time without raising its own CPU.",
    }
    print(f"  idle avg={res['idle_ms']['avg']}ms; GUI-busy avg={res['gui_busy_ms']['avg']}ms")
    return res


# --------------------------------------------------------------------------- main
def main():
    from _loader import load_sibling

    results = {"meta": meta(), "sections": {}}
    print(f"HEAD={results['meta']['head']} branch={results['meta']['branch']}")
    print(f"Python={results['meta']['python'].split()[0]} CPU={results['meta']['cpu_name']}")

    ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
    ml_mod = load_sibling("main_loop", "core/05_main_loop.py")
    tm = load_sibling("template_matching", "core/11_template_matching.py")
    cap = load_sibling("capture_pipeline", "core/17_capture_pipeline.py")
    ss = load_sibling("screenshot", "core/01_screenshot.py")

    base = cv2.imread(str(_ROOT / "tests" / "data" / "test.png"))
    if base is None:
        raise RuntimeError("Cannot read test image")
    print(f"test image: {base.shape[1]}x{base.shape[0]}")

    steps = (
        ("ocr_init", lambda: bench_ocr_init(ocr)),
        ("ocr_full_frames", lambda: bench_ocr_full_frames(ocr, base)),
        ("ocr_rois", lambda: bench_ocr_rois(ocr, base)),
        ("prepare_image", lambda: bench_prepare_image(ocr, base)),
        ("executor_overhead", lambda: bench_executor_overhead(ocr, base)),
        ("static_vs_changing", lambda: bench_static_vs_changing(ocr, base)),
        ("crop_hash_and_cache", lambda: bench_crop_hash(ml_mod, base)),
        ("rule_counts", lambda: bench_rule_counts(ml_mod, base)),
        ("template_matching", lambda: bench_template(None, tm, base)),
        ("capture", lambda: bench_capture(cap, ss)),
        ("gui_gil", lambda: bench_gui_gil(ocr)),
    )
    for name, fn in steps:
        try:
            results["sections"][name] = fn()
        except Exception as exc:
            results["sections"][name] = {"error": f"{type(exc).__name__}: {exc}"}
            print(f"  [{name}] ERROR: {exc}", flush=True)

    out = _ROOT / "devtools" / "benchmarks" / "perf_audit_bench_results.json"
    with open(out, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(f"\nWrote {out}")
    print("This script only measured; it did not modify product code, commit, or push.")


if __name__ == "__main__":
    main()
