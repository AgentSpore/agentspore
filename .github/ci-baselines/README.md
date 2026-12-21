# Backend pytest timings

The four pytest jobs use module durations in seconds to balance work. Pytest
discovery determines which tests run. Removing or adding a timing entry only
changes scheduling. The initial sample is [run 49151976496](https://github.com/AgentSpore/agentspore/actions/runs/49151976496).

For equal durations the scheduler uses the order of entries in the timing file.
When moving a test module, rename its key in place. Keep its duration and
position. Modules without timings use their path to break ties.

When shard times drift, download the four `backend-shard-*` artifacts from
a successful full run into an empty directory. Review their module timings.
To regenerate the baseline, run the following from the repository root with
the directory path as the last argument.

```sh
python3 - /path/to/receipts <<'PY'
import json, sys
from pathlib import Path

reports = [json.loads(p.read_text()) for p in Path(sys.argv[1]).rglob("shard-*.json")]
assert len(reports) == 4 and all(r["collection"] == reports[0]["collection"] for r in reports)
seconds = {m: max(0.1, round(t, 1)) for r in reports for m, t in r["seconds"].items()}
assert seconds.keys() == reports[0]["collection"].keys()
assert len(seconds) == sum(len(r["seconds"]) for r in reports)
baseline = Path(".github/ci-baselines/pytest-seconds.json")
previous = json.loads(baseline.read_text())
order = [m for m in previous if m in seconds] + sorted(seconds.keys() - previous.keys())
baseline.write_text(json.dumps({m: seconds[m] for m in order}, indent=2) + "\n")
PY
```
