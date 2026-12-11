r"""P1 supplement: real 65-rule sim_task workflow, CPU vs DirectML.

NEW isolated script (does not modify formal code or the P1 prototype core).
Run with the formal interpreter plus PYTHONPATH pointing to one isolated venv's
site-packages, so the ONLY difference between the two runs is the ONNX EP.

    $env:PYTHONPATH = "...\venv-cpu\Lib\site-packages"
    & ".\.venv\Scripts\python.exe" devtools\prototype\dml_gpu\workflow_end_to_end.py --label cpu

    $env:PYTHONPATH = "...\venv-dml\Lib\site-packages"
    $env:OTC_PROTOTYPE_DML = "1"
    & ".\.venv\Scripts\python.exe" devtools\prototype\dml_gpu\workflow_end_to_end.py --label dml

Records: init_engine() time (incl. its internal warm-up), then 100 real
_process_rules frames with the fixed seed-1 frame sequence. Cumulative totals
at 1 / 10 / 100 frames are reported without re-running init.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[3]
for _p in (_ROOT, _ROOT / "tests"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))


def pct(values, q):
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, choices=["cpu", "dml"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--frames", type=int, default=100)
    args = ap.parse_args()

    import onnxruntime as ort

    from _loader import load_sibling

    ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
    dml = os.getenv("OTC_PROTOTYPE_DML") == "1"

    if dml:
        real_cls = ocr.RapidOCR

        class DmlRapidOCR(real_cls):
            def __init__(self, *a, **kw):
                kw["det_use_dml"] = True
                kw["rec_use_dml"] = True
                super().__init__(*a, **kw)

        base_cls = DmlRapidOCR
    else:
        base_cls = ocr.RapidOCR

    builds = {"n": 0}

    class CountingRapidOCR(base_cls):
        def __init__(self, *a, **kw):
            builds["n"] += 1
            super().__init__(*a, **kw)

    ocr.RapidOCR = CountingRapidOCR

    ocr.reset_engine()
    t0 = time.perf_counter()
    ocr.init_engine()  # includes the product's tiny-image warmup
    init_ms = (time.perf_counter() - t0) * 1000.0

    providers = []
    if ocr._engine is not None:
        providers = ocr._engine.text_rec.session.session.get_providers()

    from data_frames import CORE_FRAMES

    import sim_task

    counts: dict = {}
    rule_stats: dict = {}
    ml, ml_mod = sim_task._build_loop(
        _ROOT / "tests" / "data" / "fixture_task.json", counts, rule_stats
    )
    active = [g.id for g in ml._groups if g.enabled]
    ml.set_active_groups(active)

    images = {name: sim_task._load_frame(_ROOT / "tests" / "data", name) for name in CORE_FRAMES}
    import random

    rng = random.Random(1)
    sequence = [rng.choice(CORE_FRAMES) for _ in range(args.frames)]
    rect = {
        "x": 0,
        "y": 0,
        "w": images[CORE_FRAMES[0]].shape[1],
        "h": images[CORE_FRAMES[0]].shape[0],
    }

    frame_ms = []
    ocr_calls = []
    ocr_ms = []
    hits = []
    for name in sequence:
        before_hits = ml._ocr_cache_hits
        t0 = time.perf_counter()
        ml._process_rules(images[name], dict(rect))
        frame_ms.append((time.perf_counter() - t0) * 1000.0)
        profile = ml._frame_ocr_profile
        ocr_calls.append(profile["calls"])
        ocr_ms.append(profile["ms"])
        hits.append(ml._ocr_cache_hits - before_hits)

    result = {
        "meta": {
            "label": args.label,
            "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "python": sys.version,
            "onnxruntime_version": getattr(ort, "__version__", None),
            "available_providers": ort.get_available_providers(),
            "session_providers": providers,
            "dml_flags_injected": dml,
            "task": "tests/data/fixture_task.json",
            "frame_pool": CORE_FRAMES,
            "seed": 1,
            "frames_requested": args.frames,
            "engine_reused": True,
            "init_engine_includes_internal_warmup": True,
            "engine_builds": builds["n"],
            "note": "counted RapidOCR constructions inside init_engine()",
        },
        "init_ms": round(init_ms, 3),
        "checkpoints": {},
        "frames_ms": [round(x, 2) for x in frame_ms],
        "ocr_calls_per_frame": ocr_calls,
        "ocr_ms_per_frame": [round(x, 2) for x in ocr_ms],
        "cache_hits_per_frame": hits,
    }
    for k in (1, 10, 100):
        if k > len(frame_ms):
            continue
        seq = frame_ms[:k]
        result["checkpoints"][str(k)] = {
            "init_ms": round(init_ms, 3),
            "workload_ms": round(sum(seq), 3),
            "end_to_end_ms": round(init_ms + sum(seq), 3),
            "avg_frame_ms": round(sum(seq) / k, 3),
            "p50_frame_ms": round(pct(seq, 0.5), 3),
            "p95_frame_ms": round(pct(seq, 0.95), 3) if k >= 10 else None,
            "ocr_calls_total": sum(ocr_calls[:k]),
            "ocr_ms_total": round(sum(ocr_ms[:k]), 3),
            "cache_hits_total": sum(hits[:k]),
        }
    out = _ROOT / args.out
    with open(out, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(
        json.dumps(
            {
                "meta": result["meta"],
                "init_ms": result["init_ms"],
                "checkpoints": result["checkpoints"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    print("wrote", out)


if __name__ == "__main__":
    main()
