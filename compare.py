#!/usr/bin/env python3
"""Compares benchmark results of several implementations as a Markdown table.

    python3 compare.py results/*.json

Raw times mostly measure the language; the factor after allows and may_allow is the time
relative to the baseline in the same language, a plain per-channel level check, which compares
across languages.
"""

import json
import sys


def duration(ns: float) -> str:
    if ns < 10:
        return f"{ns:.1f} ns"
    if ns < 1_000:
        return f"{ns:.0f} ns"
    if ns < 1_000_000:
        return f"{ns / 1_000:.1f} µs"
    return f"{ns / 1_000_000:.1f} ms"


def size(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KiB"


def main(paths: list[str]) -> int:
    if not paths:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    docs = []
    for path in paths:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
        if doc.get("format") != 1:
            print(f"{path}: not a format 1 result", file=sys.stderr)
            return 1
        docs.append(doc)
    docs.sort(key=lambda d: d["implementation"])

    out = ["# CLOGD benchmarks", ""]
    out.append("| Implementation | Version | Runtime | Machine | Date |")
    out.append("| --- | --- | --- | --- | --- |")
    for d in docs:
        out.append(f"| {d['implementation']} | {d['version']} | {d['runtime']} | {d['machine']} | {d['date']} |")
    out.append("")
    if any(d["quick"] for d in docs):
        out += ["> Quick runs: these numbers only show that the runners work.", ""]
    if len({d["machine"] for d in docs}) > 1:
        out += ["> The results come from different machines, so they do not compare.", ""]
    out += [
        "Times are the median per operation. The factor is the time relative to the baseline,",
        "a plain per-channel level check in the same language.",
        "",
    ]

    scenarios: list[str] = []
    table: dict[tuple[str, str, str], dict] = {}
    for d in docs:
        for r in d["results"]:
            if r["scenario"] not in scenarios:
                scenarios.append(r["scenario"])
            table[(d["implementation"], r["scenario"], r["operation"])] = r

    names = [d["implementation"] for d in docs]
    for scenario in scenarios:
        out += [f"## {scenario}", "", "| Operation | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
        for operation in ("load", "allows", "may_allow", "baseline", "memory"):
            cells = []
            for name in names:
                r = table.get((name, scenario, operation))
                if r is None:
                    cells.append("–")
                elif operation == "memory":
                    cells.append(size(r["bytes"]))
                else:
                    cell = duration(r["ns_median"])
                    base = table.get((name, scenario, "baseline"))
                    if operation in ("allows", "may_allow") and base and base["ns_median"] > 0:
                        cell += f" ({r['ns_median'] / base['ns_median']:.1f}×)"
                    cells.append(cell)
            if any(c != "–" for c in cells):
                out.append(f"| {operation} | " + " | ".join(cells) + " |")
        out.append("")

    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
