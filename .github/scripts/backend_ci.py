"""Balance full pytest modules and verify the four receipts on a clean runner."""

import json
import sys
from collections import Counter
from pathlib import Path

SHARDS = 4


def assign(collection, weights):
    groups = [set() for _ in range(SHARDS)]
    loads = [0.0] * SHARDS
    # Longest first. Give new files the observed mean seconds per test.
    known = sum(spec[0] for name, spec in collection.items() if name in weights)
    mean = sum(weights[m] for m in collection if m in weights) / known if known else 1.0
    costs = {name: weights.get(name, spec[0] * mean) for name, spec in collection.items()}
    # Preserve the measured order across file moves. Unknown modules tie by path.
    order = {name: index for index, name in enumerate(weights)}
    for name in sorted(costs, key=lambda n: (-costs[n], order.get(n, len(order)), n)):
        index = loads.index(min(loads))
        groups[index].add(name)
        loads[index] += costs[name]
    return groups


def verify(reports, floor):
    if len(reports) != SHARDS:
        raise ValueError("Missing or unexpected shard")
    collection = reports[0]["collection"]
    if not collection or any(r["collection"] != collection for r in reports):
        raise ValueError("Empty or inconsistent pytest collection")
    modules = Counter()
    for report in reports:
        if not report["selected"]:
            raise ValueError("Empty shard")
        modules.update(report["selected"])
    if modules != Counter(collection.keys()):
        raise ValueError("Missing, duplicate or unexpected test modules")
    starts = sum(r["starts"] for r in reports)
    passed = sum(r["passed"] for r in reports)
    print(
        f"modules={len(modules)}, tests={sum(v[0] for v in collection.values())}, "
        f"container starts={starts}, tier passed={passed}"
    )
    if starts < floor["container_starts"] or passed < floor["tier_passed"]:
        raise ValueError("Container-backed tier below baseline")


if __name__ == "__main__":
    folder = Path(sys.argv[1])
    baseline = Path(__file__).parents[1] / "ci-baselines/pg-tier-floor.txt"
    floor = dict(
        line.split()
        for line in baseline.read_text().splitlines()
        if line.strip() and not line.startswith("#")
    )
    reports = [json.loads((folder / f"shard-{i}.json").read_text()) for i in range(SHARDS)]
    verify(reports, {k: int(v) for k, v in floor.items()})
    timings = {m: t for r in reports for m, t in r["seconds"].items()}
    for module, seconds in sorted(timings.items(), key=lambda item: -item[1])[:20]:
        print(f"{seconds:8.2f}s {module}")
