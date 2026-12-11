r"""Compare OCR output signatures produced by the CPU and DirectML prototype runs.

Reads results/cpu.json and results/dml.json; reports exact matches, text differences,
confidence deltas and box deltas. Prototype only, no formal code involved.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(label):
    with open(HERE / "results" / f"{label}.json", encoding="utf-8") as f:
        return json.load(f)


def match(a, b):
    """Greedy match by identical text first, then proximity of box centres."""
    used_b = set()
    matched_a = set()
    pairs = []
    for ia, x in enumerate(a):
        best = None
        for ib, y in enumerate(b):
            if ib in used_b or y["text"] != x["text"]:
                continue
            ca = x["box"][0]
            cb = y["box"][0]
            d = abs(ca[0] - cb[0]) + abs(ca[1] - cb[1])
            if best is None or d < best[0]:
                best = (d, ib, y)
        if best:
            used_b.add(best[1])
            matched_a.add(ia)
            pairs.append((x, best[2], best[1]))
    missing = [x for i, x in enumerate(a) if i not in matched_a]
    added = [y for i, y in enumerate(b) if i not in used_b]
    return pairs, missing, added


def main():
    cpu = load("cpu")
    dml = load("dml")
    report = {
        "models_identical": cpu["env"]["model_sha256"] == dml["env"]["model_sha256"],
        "sizes": {},
    }
    for name in cpu["results"]:
        ca = cpu["results"][name]["signature"]
        da = dml["results"][name]["signature"]
        pairs, missing, added = match(ca, da)
        conf_deltas = [round(y["confidence"] - x["confidence"], 6) for x, y, _ in pairs]
        box_deltas = [
            round(
                max(abs(x["box"][j][k] - y["box"][j][k]) for j in range(4) for k in range(2)),
                3,
            )
            for x, y, _ in pairs
        ]
        exact = sum(1 for x, y, _ in pairs if x == y)
        report["sizes"][name] = {
            "cpu_boxes": len(ca),
            "dml_boxes": len(da),
            "matched_same_text": len(pairs),
            "exact_identical_records": exact,
            "missing_in_dml": [x["text"] for x in missing],
            "added_in_dml": [y["text"] for y in added],
            "max_confidence_delta": max((abs(x) for x in conf_deltas), default=0.0),
            "max_box_delta_px": max(box_deltas, default=0.0),
            "confidence_deltas": conf_deltas,
            "box_deltas_px": box_deltas,
        }
        r = report["sizes"][name]
        print(
            f"{name}: CPU={r['cpu_boxes']} DML={r['dml_boxes']} matched={r['matched_same_text']} "
            f"exact={r['exact_identical_records']} maxΔconf={r['max_confidence_delta']} "
            f"maxΔbox={r['max_box_delta_px']}px missing={r['missing_in_dml']} added={r['added_in_dml']}"
        )
    p = HERE / "results" / "quality_compare.json"
    with open(p, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print("wrote", p)


if __name__ == "__main__":
    main()
