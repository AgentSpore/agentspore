"""Resolve the loaded image by immutable Buildx output, never by a tag."""

import json
import re
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

DIGEST = re.compile(r"sha256:[a-f0-9]{64}")


def available(digest: str) -> bool:
    probe = subprocess.run(
        ["docker", "image", "inspect", "--format", "{{.Id}}", digest],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    return probe.returncode == 0 and probe.stdout.strip() == digest


def resolve(iid: str, build: Mapping[str, object]) -> str:
    """Require the manifest and config to come from the same build."""
    if not DIGEST.fullmatch(iid):
        raise ValueError("invalid image id")
    if available(iid):
        return iid
    manifest = build.get("containerimage.digest")
    if (
        build.get("containerimage.config.digest") == iid
        and isinstance(manifest, str)
        and DIGEST.fullmatch(manifest)
        and available(manifest)
    ):
        return manifest
    raise ValueError("image unavailable")


def main(directory: Path) -> int:
    try:
        iid = (directory / "image.id").read_text().strip()
        build = json.loads((directory / "build.json").read_text())
        if not isinstance(build, dict):
            raise ValueError("invalid build metadata")
        print(resolve(iid, build))
    except (OSError, ValueError, subprocess.SubprocessError):
        print("release_images_image_id", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
