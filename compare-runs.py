#!/usr/bin/env python3
"""Compares benchmark runs of one implementation, a base against a head, as a Markdown table.

    python3 compare-runs.py RUNS/base RUNS/head [--scenarios=URL]

Each directory holds one result file per round, with the same file names on both sides: round N
of the base ran right before or after round N of the head. The change is the median of the
per-round ratios head / base, so a slow spell of the machine, which hits both sides of a round,
cancels out; the range shows the lowest and highest ratio. The baseline runs the same code on
both sides, so its change is the machine's drift: it is not a result, and a large one is a warning.
"""

import json
import statistics
import sys
from pathlib import Path

from notes import baseline_code

NOISE = 0.10  # changes below 10% are within what one shared runner varies between runs
DRIFT = 0.05  # a baseline that moved more than 5% means the machine changed during the run


def duration(ns: float) -> str:
    if ns < 10:
        return f"{ns:.1f} ns"
    if ns < 1_000:
        return f"{ns:.0f} ns"
    if ns < 1_000_000:
        return f"{ns / 1_000:.1f} µs"
    return f"{ns / 1_000_000:.1f} ms"


def size(n: float) -> str:
    return f"{n:.0f} B" if n < 1024 else f"{n / 1024:.1f} KiB"


def percent(ratio: float) -> str:
    return f"{round((ratio - 1) * 100):+d}%"


Key = tuple[str, str]


def load(path: Path) -> tuple[dict, dict[Key, float]]:
    """A result file's header and its value per (scenario, operation): median time or bytes."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    values = {}
    for r in doc["results"]:
        value = r.get("ns_median", r.get("bytes"))
        if value is not None:
            values[(r["scenario"], r["operation"])] = value
    return doc, values


def main(args: list[str]) -> int:
    url = next((a.removeprefix("--scenarios=") for a in args if a.startswith("--scenarios=")), "")
    args = [a for a in args if not a.startswith("--scenarios=")]
    if len(args) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    base_dir, head_dir = Path(args[0]), Path(args[1])
    names = sorted(p.name for p in base_dir.glob("*.json"))
    if not names or names != sorted(p.name for p in head_dir.glob("*.json")):
        print(f"{base_dir} and {head_dir} need result files with the same names, one per round.", file=sys.stderr)
        return 1

    rounds = [(load(base_dir / n), load(head_dir / n)) for n in names]
    (base_doc, _), (head_doc, _) = rounds[0]
    keys = [k for k in rounds[0][0][1] if all(k in b and k in h for (_, b), (_, h) in rounds)]
    ratios = {k: [h[k] / b[k] for (_, b), (_, h) in rounds if b[k]] for k in keys}
    drift = [r for k in keys if k[1] == "baseline" for r in ratios[k]]

    print(f"## {head_doc['implementation']}: {base_doc['version']} → {head_doc['version']}")
    print()
    print(
        f"{head_doc['runtime']} on {head_doc['machine']}. {len(rounds)} rounds, base and head in "
        f"turns; the change is the median of the rounds' ratios, the range their lowest and highest. "
        f"A change under {NOISE:.0%} is within the noise of a shared runner."
    )
    print()
    if drift:
        moved = statistics.median(drift)
        line = f"Machine drift: {percent(moved)}."
        if abs(moved - 1) > DRIFT:
            line = f"> ⚠️ {line} More than {DRIFT:.0%}: the machine changed during the run; run it again."
        print(line)
        print()
        print(
            "The baseline is a plain lookup of the channel's level in a map, the same code on both sides, "
            "so its change is the machine, not the code. Only the scenarios a map can decide have one: "
            "not wide (its globs match names a map would have to list in advance) or extended (it reads "
            "fields and messages)."
        )
        print()
        print("\n".join(baseline_code(head_doc["language"])))

    if url:
        print(f"The scenarios: [scenarios.json]({url}).")
        print()
    print("| Scenario | Operation | Base | Head | Change | Range |")
    print("| --- | --- | --- | --- | --- | --- |")
    for key in keys:
        if key[1] == "baseline" or not ratios[key]:
            continue
        show = size if key[1] == "memory" else duration
        base = statistics.median(b[key] for (_, b), _ in rounds)
        head = statistics.median(h[key] for _, (_, h) in rounds)
        change = statistics.median(ratios[key])
        text = percent(change)
        if abs(change - 1) >= NOISE:
            text = f"**{text}**"
        spread = f"{percent(min(ratios[key]))} … {percent(max(ratios[key]))}"
        print(f"| {key[0]} | {key[1]} | {show(base)} | {show(head)} | {text} | {spread} |")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
