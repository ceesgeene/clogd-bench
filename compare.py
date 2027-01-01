#!/usr/bin/env python3
"""Compares benchmark results of several implementations as Markdown tables and charts.

    python3 compare.py results/*.json

Raw times mostly measure the language; the factor after allows and may_allow is the time
relative to the baseline in the same language, a plain per-channel level check, which compares
across languages. A full run on one machine also gets Mermaid bar charts of that factor and
of the load time.
"""

import json
import sys
from pathlib import Path

from notes import BASELINE_CODE, baseline_code, scenario_details


SCENARIOS = Path(__file__).resolve().parent / "scenarios" / "scenarios.json"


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


def chart(title: str, axis: str, bars: list[tuple[str, float]]) -> list[str]:
    """A Mermaid bar chart, which GitHub renders in Markdown; one bar per implementation."""
    top = max(v for _, v in bars)
    labels = ", ".join(f'"{name}"' for name, _ in bars)
    values = ", ".join(f"{v:.3g}" for _, v in bars)
    return [
        "```mermaid",
        "xychart-beta",
        f'    title "{title}"',
        f"    x-axis [{labels}]",
        f'    y-axis "{axis}" 0 --> {top * 1.1:.3g}',
        f"    bar [{values}]",
        "```",
        "",
    ]


def load_chart(scenario: str, loads: list[tuple[str, float]]) -> list[str]:
    """Load times in the unit that suits the slowest one."""
    top = max(ns for _, ns in loads)
    unit, scale = ("ms", 1_000_000) if top >= 1_000_000 else ("µs", 1_000) if top >= 1_000 else ("ns", 1)
    return chart(f"{scenario}: load", unit, [(name, ns / scale) for name, ns in loads])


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
        "a plain per-channel level check in the same language: a lookup of the channel's level in",
        "a map, checked to make the same decisions. Only the scenarios a map can decide have one:",
        "not wide, whose globs match names no map lists, and not extended, which reads fields and",
        "messages.",
        "",
        "<details><summary>The baseline in each language</summary>",
        "",
    ]
    for language in sorted({d["language"] for d in docs if d["language"] in BASELINE_CODE}):
        out += [f"{language}:", ""] + baseline_code(language)
    out += ["</details>", ""]

    definitions = {s["name"]: s for s in json.loads(SCENARIOS.read_text(encoding="utf-8"))["scenarios"]}

    scenarios: list[str] = []
    table: dict[tuple[str, str, str], dict] = {}
    for d in docs:
        for r in d["results"]:
            if r["scenario"] not in scenarios:
                scenarios.append(r["scenario"])
            table[(d["implementation"], r["scenario"], r["operation"])] = r

    names = [d["implementation"] for d in docs]
    # Charts only for numbers that compare: a full run on one machine.
    charts = not any(d["quick"] for d in docs) and len({d["machine"] for d in docs}) == 1
    for scenario in scenarios:
        out += [f"## {scenario}", ""]
        if scenario in definitions:
            out += scenario_details(definitions[scenario])
        out += ["| Operation | " + " | ".join(names) + " |", "|---" * (len(names) + 1) + "|"]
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
        if charts:
            factors, loads = [], []
            for name in names:
                r, base = table.get((name, scenario, "allows")), table.get((name, scenario, "baseline"))
                if r and base and base["ns_median"] > 0:
                    factors.append((name, r["ns_median"] / base["ns_median"]))
                if load := table.get((name, scenario, "load")):
                    loads.append((name, load["ns_median"]))
            if factors:
                out += chart(f"{scenario}: allows, relative to the baseline", "× baseline", factors)
            if loads:
                out += load_chart(scenario, loads)

    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
