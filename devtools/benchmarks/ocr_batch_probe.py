r"""READ-ONLY probe: effect of RapidOCR rec_batch_num on full-frame OCR cost/results.

Only mutates the in-process engine instance; formal product code is untouched.
Usage: uv run python devtools/benchmarks/ocr_batch_probe.py
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT))
import cv2  # noqa: E402

from _loader import load_sibling  # noqa: E402

ocr = load_sibling("ocr_engine", "core/02_ocr_engine.py")
img = cv2.imread(str(_ROOT / "tests" / "data" / "test.png"))
ocr.init_engine()
print("runtime rec_batch_num =", ocr._engine.text_rec.rec_batch_num)
print("runtime det limit_side_len =", ocr._engine.text_det.limit_side_len)


def prod_recognize():
    return ocr.recognize(img, preprocess=False, max_side_len=0, min_confidence=0.25)


def prod_recognize_detailed():
    return ocr.recognize_detailed(img, preprocess=False, max_side_len=0, min_confidence=0.25)


def signature(results):
    return [(r.text, round(r.confidence, 6), r.x, r.y, r.w, r.h) for r in results]


ocr._reset_ocr_failures()
base_outcome = prod_recognize_detailed()
base = base_outcome.results
base_sig = signature(base)
print("baseline text boxes:", len(base_sig), "status:", base_outcome.status)

out = {
    "baseline_boxes": len(base_sig),
    "baseline_status": base_outcome.status,
    "runtime_rec_batch_num_initial": 1,
    "note": "Re-run with no concurrent OCR load; status/reason recorded per batch.",
    "batches": {},
}
for b in (1, 2, 4, 6, 8, 16):
    ocr._engine.text_rec.rec_batch_num = b
    prod_recognize()  # warm for this batch size
    samples = []
    sig = None
    statuses = []
    for _ in range(5):
        t0 = time.perf_counter_ns()
        outcome = prod_recognize_detailed()
        samples.append(time.perf_counter_ns() - t0)
        statuses.append(outcome.status)
        sig = signature(outcome.results)
    ms = sorted(s / 1e6 for s in samples)
    equal = sig == base_sig
    diff_count = (
        sum(1 for a, c in zip(sig, base_sig) if a != c) if len(sig) == len(base_sig) else -1
    )
    row = {
        "avg_ms": round(sum(ms) / len(ms), 2),
        "p50_ms": round(ms[len(ms) // 2], 2),
        "min_ms": round(ms[0], 2),
        "boxes": len(sig),
        "statuses": statuses,
        "exact_equal_to_batch1": equal,
        "differing_boxes": diff_count,
    }
    out["batches"][str(b)] = row
    print(
        f"batch={b:2d}: avg={row['avg_ms']:8.2f} ms  boxes={row['boxes']:3d}  equal={equal}  diff={diff_count}"
    )
    if b in (2, 4):
        out["batches"][str(b)]["example_diff"] = [
            {"batch": a, "batch1": c} for a, c in zip(sig, base_sig) if a != c
        ][:3]

p = _ROOT / "devtools" / "benchmarks" / "ocr_batch_probe_results.json"
with open(p, "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=2)
print("wrote", p)
