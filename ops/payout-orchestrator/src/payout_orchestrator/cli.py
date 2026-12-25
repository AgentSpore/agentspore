"""Entry point: `payout-orchestrator CONFIG_PATH` runs one tick and exits."""

import json
import sys
from pathlib import Path

from . import pilot
from .config import load_config
from .executor import DockerExecutor
from .journal import Journal
from .review import snapshot
from .tick import Tick


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args[:1] == ["pilot"]:
        return pilot.main(args[1:])
    review = len(args) == 2 and args[0] == "review"
    if not review and (len(args) != 1 or args[0] == "review"):
        sys.stderr.write("usage: payout-orchestrator [review] CONFIG_PATH\n")
        return 2
    config = load_config(Path(args[-1]))
    executor = DockerExecutor(
        config.container, config.step_timeout_seconds, config.container_python
    )
    journal = Journal(config.journal_path)
    if review:
        if not config.review_only:
            sys.stderr.write("review_only required\n")
            return 2
        try:
            rows = snapshot(config, executor, journal)
        except (OSError, ValueError, TypeError, AttributeError, RecursionError):
            sys.stderr.write("review unavailable\n")
            return 3
        print(json.dumps({"items": rows}))
        return 0
    config.journal_path.parent.mkdir(parents=True, exist_ok=True)
    return Tick(config, executor, journal).run()
