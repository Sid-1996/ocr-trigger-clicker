r"""Print CPU vs DML end-to-end workflow ratios from workflow_*.json."""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(label):
    with open(HERE / "results" / f"workflow_{label}.json", encoding="utf-8") as f:
        return json.load(f)


def main():
    c, d = load("cpu"), load("dml")
    for label, data in (("CPU", c), ("DML", d)):
        m = data["meta"]
        print(
            label,
            "ORT",
            m["onnxruntime_version"],
            "providers",
            m["available_providers"],
            "session",
            m["session_providers"],
            "builds",
            m["engine_builds"],
            "dml_flags",
            m["dml_flags_injected"],
            "init_ms",
            data["init_ms"],
        )
    print()
    for k in ("1", "10", "100"):
        a, b = c["checkpoints"][k], d["checkpoints"][k]
        print(
            f"k={k:>3}: init {a['init_ms']:>8} vs {b['init_ms']:>8} "
            f"({b['init_ms'] / a['init_ms']:.2f}x) | "
            f"workload {a['workload_ms']:>9} vs {b['workload_ms']:>9} "
            f"({b['workload_ms'] / a['workload_ms']:.2f}x) | "
            f"E2E {a['end_to_end_ms']:>9} vs {b['end_to_end_ms']:>9} "
            f"({b['end_to_end_ms'] / a['end_to_end_ms']:.2f}x) | "
            f"avg/frame {a['avg_frame_ms']:>7} vs {b['avg_frame_ms']:>7} | "
            f"p95 {a['p95_frame_ms']} vs {b['p95_frame_ms']}"
        )
    a, b = c["checkpoints"]["100"], d["checkpoints"]["100"]
    print()
    print(
        "100f OCR ms/frame:",
        round(a["ocr_ms_total"] / 100, 2),
        "vs",
        round(b["ocr_ms_total"] / 100, 2),
    )
    print(
        "100f cache hits/frame:",
        round(a["cache_hits_total"] / 100, 2),
        "vs",
        round(b["cache_hits_total"] / 100, 2),
    )
    print(
        "100f OCR calls/frame:",
        round(a["ocr_calls_total"] / 100, 2),
        "vs",
        round(b["ocr_calls_total"] / 100, 2),
    )


if __name__ == "__main__":
    main()
