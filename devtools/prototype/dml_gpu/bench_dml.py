r"""Isolated CPU vs DirectML RapidOCR A/B benchmark (prototype only).

Runs identically in two separate venvs. Does NOT import or modify the formal project code.
Usage:
    <venv>\Scripts\python.exe bench_dml.py --label cpu  --out results/cpu.json
    <venv>\Scripts\python.exe bench_dml.py --label dml  --out results/dml.json
"""

from __future__ import annotations

import argparse
import gc
import json
import os
import platform
import subprocess
import sys
import threading
import time
from datetime import datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
import psutil  # noqa: E402
from rapidocr_onnxruntime import RapidOCR  # noqa: E402

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
IMAGE = ROOT / "tests" / "data" / "test.png"
MODEL = HERE / "models" / "chinese_cht_rec_mobile.onnx"
DICT = HERE / "models" / "chinese_cht_dict.txt"
NVIDIA_SMI = Path(r"C:\Windows\System32\nvidia-smi.exe")


def pkg(name):
    try:
        return version(name)
    except PackageNotFoundError:
        return None


def pct(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def stats(samples_ms):
    s = sorted(samples_ms)
    if not s:
        return {"n": 0}
    return {
        "n": len(s),
        "min": round(s[0], 3),
        "avg": round(sum(s) / len(s), 3),
        "p50": round(pct(s, 0.5), 3),
        "p95": round(pct(s, 0.95), 3),
        "p99": round(pct(s, 0.99), 3),
        "max": round(s[-1], 3),
    }


class GpuSampler:
    def __init__(self):
        self.samples = []
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        while not self._stop.is_set():
            if NVIDIA_SMI.exists():
                try:
                    out = (
                        subprocess.check_output(
                            [
                                str(NVIDIA_SMI),
                                "--query-gpu=utilization.gpu,memory.used",
                                "--format=csv,noheader,nounits",
                            ],
                            text=True,
                            timeout=3,
                        )
                        .strip()
                        .splitlines()[0]
                    )
                    u, m = [x.strip() for x in out.split(",")][:2]
                    self.samples.append((float(u), float(m)))
                except Exception:
                    pass
            self._stop.wait(0.2)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=2)
        util = [x[0] for x in self.samples]
        mem = [x[1] for x in self.samples]
        return {
            "samples": len(util),
            "util_avg": round(sum(util) / len(util), 1) if util else None,
            "util_max": max(util) if util else None,
            "mem_used_min_mib": min(mem) if mem else None,
            "mem_used_max_mib": max(mem) if mem else None,
        }


def session_info(engine):
    def info(infer):
        s = infer.session
        return {
            "providers": s.get_providers(),
            "provider_options": s.get_provider_options(),
            "use_dml_flag": getattr(infer, "use_directml", None),
            "use_cuda_flag": getattr(infer, "use_cuda", None),
        }

    return {
        "det": info(engine.text_det.infer),
        "rec": info(engine.text_rec.session),
    }


def signature(ocr_result):
    """Normalise RapidOCR result into comparable (text, box, confidence) triples."""
    if not ocr_result or ocr_result[0] is None:
        return []
    out = []
    for box, text, score in ocr_result[0]:
        out.append(
            {
                "text": text,
                "box": [[round(float(x), 2), round(float(y), 2)] for x, y in box],
                "confidence": round(float(score), 6),
            }
        )
    return out


def make_images():
    base = cv2.imread(str(IMAGE))
    if base is None:
        raise RuntimeError(f"cannot read {IMAGE}")
    h, w = base.shape[:2]
    # ROI windows chosen to contain visible text in tests/data/test.png,
    # so the benchmark exercises detection + recognition rather than detection only.
    return {
        "roi_200x100": base[40:140, 60:260].copy(),
        "roi_600x400": base[0:400, 0:600].copy(),
        "full_1280x720": cv2.resize(base, (1280, 720), interpolation=cv2.INTER_AREA),
        "full_1920x1080": base,
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, choices=["cpu", "dml"])
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    import onnxruntime as ort

    env = {
        "label": args.label,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "python": sys.version,
        "platform": platform.platform(),
        "versions": {
            "onnxruntime_module": getattr(ort, "__version__", None),
            "onnxruntime_metadata": pkg("onnxruntime"),
            "onnxruntime_directml_metadata": pkg("onnxruntime-directml"),
            "rapidocr-onnxruntime": pkg("rapidocr-onnxruntime"),
            "opencv-python": pkg("opencv-python"),
            "numpy": pkg("numpy"),
            "psutil": pkg("psutil"),
        },
        "available_providers": ort.get_available_providers(),
        "image": str(IMAGE),
        "model": str(MODEL),
        "model_sha256": None,
        "params": {
            "det_limit_type": "max",
            "det_limit_side_len": 480,
            "use_cls": False,
            "rec_img_shape": [3, 48, 320],
            "rec_batch_num": 1,
            "min_confidence": 0.25,
            "dml_requested": args.label == "dml",
        },
    }
    import hashlib

    env["model_sha256"] = hashlib.sha256(MODEL.read_bytes()).hexdigest()
    print(json.dumps({"env": env}, ensure_ascii=False, indent=2), flush=True)

    kwargs = dict(
        det_limit_type="max",
        det_limit_side_len=480,
        use_cls=False,
        provider=["DmlExecutionProvider", "CPUExecutionProvider"],
        rec_model_path=str(MODEL),
        rec_keys_path=str(DICT),
        rec_img_shape=[3, 48, 320],
        rec_batch_num=1,
    )
    if args.label == "dml":
        kwargs["det_use_dml"] = True
        kwargs["rec_use_dml"] = True

    t0 = time.perf_counter()
    engine = RapidOCR(**kwargs)
    env["init_ms"] = round((time.perf_counter() - t0) * 1000, 3)
    env["sessions"] = session_info(engine)

    # Mirror the formal product's monkey-patch (core/02_ocr_engine.py:203-214):
    # the custom rec model has static width 320, so max_wh_ratio must be capped.
    _rec = engine.text_rec
    _orig_resize = type(_rec).resize_norm_img

    def _patched_resize(self, img, max_wh_ratio):
        max_wh_ratio = min(max_wh_ratio, self.rec_image_shape[2] / self.rec_image_shape[1])
        return _orig_resize(self, img, max_wh_ratio)

    _rec.resize_norm_img = _patched_resize.__get__(_rec, type(_rec))
    env["resize_patch"] = "same as core/02_ocr_engine.py:203-214"

    print("init_ms =", env["init_ms"], flush=True)
    print("sessions =", json.dumps(env["sessions"], ensure_ascii=False), flush=True)

    images = make_images()
    proc = psutil.Process()
    results = {}

    # product-equivalent warm-up (tiny white image with text)
    warm = np.full((96, 256, 3), 255, dtype=np.uint8)
    cv2.putText(warm, "warmup", (12, 60), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 0), 2)
    t0 = time.perf_counter()
    engine(warm, use_cls=False)
    env["warmup_ms"] = round((time.perf_counter() - t0) * 1000, 3)

    for name, img in images.items():
        big = name.startswith("full")
        n = 5 if big else 12
        t0 = time.perf_counter_ns()
        engine(img, use_cls=False)
        first_ms = (time.perf_counter_ns() - t0) / 1e6

        proc.cpu_percent(interval=None)
        gpu = GpuSampler()
        gpu.start()
        gc.collect()
        samples = []
        sig = []
        for i in range(n):
            t0 = time.perf_counter_ns()
            out = engine(img, use_cls=False)
            samples.append((time.perf_counter_ns() - t0) / 1e6)
            if i == 0:
                sig = signature(out)
        cpu_pct = proc.cpu_percent(interval=None)
        gpu_stats = gpu.stop()

        results[name] = {
            "shape": list(img.shape),
            "first_inference_ms": round(first_ms, 3),
            "warm": stats(samples),
            "cpu_percent": round(cpu_pct, 1),
            "cpu_percent_per_core": round(cpu_pct / (os.cpu_count() or 1), 1),
            "gpu": gpu_stats,
            "signature": sig,
        }
        print(
            f"  {name}: first={first_ms:.1f}ms warm_p50={results[name]['warm']['p50']} "
            f"p95={results[name]['warm']['p95']} cpu%={cpu_pct:.1f} gpu%={gpu_stats['util_avg']}",
            flush=True,
        )

    # long-run stability at 600x400
    img = images["roi_600x400"]
    rss0 = proc.memory_info().rss
    gpu = GpuSampler()
    gpu.start()
    proc.cpu_percent(interval=None)
    long_samples = []
    failures = 0
    empty_results = 0
    for _ in range(60):
        t0 = time.perf_counter_ns()
        try:
            out = engine(img, use_cls=False)
            if out is None or out[0] is None:
                empty_results += 1  # no text detected is not an inference failure
        except Exception:
            failures += 1
        long_samples.append((time.perf_counter_ns() - t0) / 1e6)
    cpu_pct = proc.cpu_percent(interval=None)
    gpu_stats = gpu.stop()
    rss1 = proc.memory_info().rss
    env["stability"] = {
        "iterations": 60,
        "exceptions": failures,
        "empty_results_no_text": empty_results,
        "warm": stats(long_samples),
        "rss_start_mib": round(rss0 / 1048576, 1),
        "rss_end_mib": round(rss1 / 1048576, 1),
        "rss_growth_mib": round((rss1 - rss0) / 1048576, 1),
        "cpu_percent": round(cpu_pct, 1),
        "gpu": gpu_stats,
    }
    print("stability =", json.dumps(env["stability"], ensure_ascii=False), flush=True)

    out_path = HERE / args.out
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump({"env": env, "results": results}, f, ensure_ascii=False, indent=2)
    print("wrote", out_path, flush=True)


if __name__ == "__main__":
    main()
