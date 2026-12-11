r"""Prototype evidence: which Execution Provider actually executes each ONNX node?

ORT 1.24 enables profiling via SessionOptions (InferenceSession has no .enable_profiling).
We create fresh sessions with the SAME models and SAME provider list as the RapidOCR
sessions, run one inference each, and inspect the resulting profile JSON.
Runs only in the DML venv.
Usage: <dml-venv>\python.exe provider_evidence.py --out results/provider_evidence.json
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

import numpy as np
import onnxruntime as ort
import rapidocr_onnxruntime

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
PKG = Path(rapidocr_onnxruntime.__file__).resolve().parent


def run_profiled(model: Path, label: str, out_dir: Path):
    prefix = out_dir / f"{label}_profile"
    opts = ort.SessionOptions()
    opts.profile_file_prefix = str(prefix)
    opts.enable_profiling = True
    opts.log_severity_level = 4
    sess = ort.InferenceSession(
        str(model),
        sess_options=opts,
        providers=["DmlExecutionProvider", "CPUExecutionProvider"],
    )
    inp = sess.get_inputs()[0]
    shape = [d if isinstance(d, int) else 1 for d in inp.shape]
    feed = {inp.name: np.zeros(shape, dtype=np.float32)}
    sess.run([o.name for o in sess.get_outputs()], feed)
    profile_path = Path(sess.end_profiling())
    with open(profile_path, encoding="utf-8") as f:
        prof = json.load(f)
    providers = Counter()
    names = {}
    for ev in prof:
        if ev.get("cat") != "Node" or "provider" not in ev:
            continue
        p = ev["provider"]
        providers[p] += 1
        names.setdefault(p, []).append(ev.get("name", ""))
    return {
        "model": str(model),
        "input_shape": str(inp.shape),
        "session_providers": sess.get_providers(),
        "node_provider_counts": dict(providers),
        "node_names": {k: v[:12] for k, v in names.items()},
        "profile_file": str(profile_path),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results/provider_evidence.json")
    args = ap.parse_args()
    out_dir = HERE / "results"
    out_dir.mkdir(parents=True, exist_ok=True)

    report = {
        "note": "Fresh ORT sessions with the same models and provider list as the RapidOCR prototype; "
        "per-node provider assignment from ORT profiling proves GPU/CPU execution.",
        "det": run_profiled(PKG / "models" / "ch_PP-OCRv4_det_infer.onnx", "det", out_dir),
        "rec": run_profiled(HERE / "models" / "chinese_cht_rec_mobile.onnx", "rec", out_dir),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    with open(HERE / args.out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
