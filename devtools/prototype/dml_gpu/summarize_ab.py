r"""Print CPU vs DirectML A/B summary tables from the two result JSONs."""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load(label):
    with open(HERE / "results" / f"{label}.json", encoding="utf-8") as f:
        return json.load(f)


def main():
    cpu, dml = load("cpu"), load("dml")
    print("=== ENV ===")
    for label, d in (("CPU", cpu), ("DML", dml)):
        e = d["env"]
        print(
            label,
            "ORT",
            e["versions"]["onnxruntime_module"],
            "| providers",
            e["available_providers"],
            "| init_ms",
            e["init_ms"],
            "| warmup_ms",
            e.get("warmup_ms"),
        )
        print("   sessions:", json.dumps(e["sessions"], ensure_ascii=False))
    print("\n=== PER SIZE ===")
    print(
        f"{'size':<16} {'CPU p50':>9} {'DML p50':>9} {'speedup':>8} {'CPU p95':>9} {'DML p95':>9} "
        f"{'CPU cpu%':>9} {'DML cpu%':>9} {'DML gpu%':>9} {'DML gpuMiB':>11}"
    )
    for name in cpu["results"]:
        c, d = cpu["results"][name], dml["results"][name]
        sp = c["warm"]["p50"] / d["warm"]["p50"] if d["warm"]["p50"] else 0
        print(
            f"{name:<16} {c['warm']['p50']:>9} {d['warm']['p50']:>9} {sp:>7.2f}x "
            f"{c['warm']['p95']:>9} {d['warm']['p95']:>9} "
            f"{c['cpu_percent']:>9} {d['cpu_percent']:>9} "
            f"{d['gpu']['util_avg']:>9} {d['gpu']['mem_used_max_mib']:>11}"
        )
    print("\n=== STABILITY ===")
    for label, d in (("CPU", cpu), ("DML", dml)):
        s = d["env"]["stability"]
        print(label, json.dumps(s, ensure_ascii=False))


if __name__ == "__main__":
    main()
