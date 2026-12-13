"""Collect the same suite on each runner. Select whole modules, including new ones."""

import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

import pytest
from backend_ci import assign
from testcontainers.core.container import DockerContainer

SHARD = int(os.environ["CI_SHARD"])
COLLECTION = defaultdict(list)
SELECTED = set()
ATTEMPTED = set()
STARTS = Counter()
SECONDS = Counter()
PASSED = Counter()
UNAVAILABLE = set()
EXECUTED = Counter()
_start = DockerContainer.start


def start(self, *args, **kwargs):
    # Record actual starts, including containers from fixtures defined in conftest.
    module = os.environ["PYTEST_CURRENT_TEST"].split("::")[0]
    ATTEMPTED.add(module)
    result = _start(self, *args, **kwargs)
    STARTS[module] += 1
    return result


DockerContainer.start = start


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    for item in items:
        COLLECTION[item.nodeid.split("::")[0]].append(item.nodeid)
    baseline = Path(__file__).parents[1] / "ci-baselines/pytest-seconds.json"
    selected = assign(manifest(), json.loads(baseline.read_text()))[SHARD]
    SELECTED.update(selected)
    keep, drop = [], []
    for item in items:
        (keep if item.nodeid.split("::")[0] in selected else drop).append(item)
    items[:] = keep
    config.hook.pytest_deselected(items=drop)


def manifest():
    return {
        module: [len(ids), hashlib.sha256(json.dumps(ids).encode()).hexdigest()]
        for module, ids in COLLECTION.items()
    }


def pytest_runtest_logreport(report):
    name = report.nodeid.split("::")[0]
    SECONDS[name] += report.duration
    if report.when == "setup":
        EXECUTED[report.nodeid] += 1
    if report.when == "call" and report.passed:
        PASSED[name] += 1
    if report.skipped:
        reason = report.longrepr[2] if isinstance(report.longrepr, tuple) else report.longrepr
        if re.search(r"testcontainers|asyncpg|docker", str(reason), re.I):
            UNAVAILABLE.add(name)


def pytest_sessionfinish(session, exitstatus):
    if exitstatus:
        return
    expected = Counter(node for m in SELECTED for node in COLLECTION[m])
    if not expected or expected != EXECUTED:
        raise pytest.UsageError("Incomplete or duplicate test execution")
    if unavailable := UNAVAILABLE.intersection(ATTEMPTED):
        raise pytest.UsageError(f"Backend unavailable in {sorted(unavailable)}")
    receipt = {
        "collection": manifest(),
        "selected": sorted(SELECTED),
        "starts": sum(STARTS.values()),
        "passed": sum(PASSED[m] for m in STARTS),
        "seconds": {m: round(SECONDS[m], 3) for m in SELECTED},
    }
    (Path(os.environ["RUNNER_TEMP"]) / f"shard-{SHARD}.json").write_text(
        json.dumps(receipt, sort_keys=True)
    )
