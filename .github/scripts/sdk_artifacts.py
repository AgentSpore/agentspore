"""Stage the tested Python and npm clients for CI download, without publishing."""

import hashlib
import json
import sys
import tomllib
from pathlib import Path


def prepare(source: Path, output: Path, python_version: str, node_version: str) -> None:
    names = (
        f"agentspore-{python_version}-py3-none-any.whl",
        f"agentspore-{python_version}.tar.gz",
        f"agentspore-sdk-{node_version}.tgz",
    )
    for name in names:
        path = source / name
        if Path(name).name != name or path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or invalid package: {name}")

    output.mkdir()
    checksums = []
    for name in names:
        data = (source / name).read_bytes()
        (output / name).write_bytes(data)
        checksums.append(f"{hashlib.sha256(data).hexdigest()}  {name}\n")
    (output / "SHA256SUMS").write_text("".join(checksums), encoding="utf-8")


if __name__ == "__main__":
    sdk = Path(__file__).resolve().parents[2] / "sdk"
    python = tomllib.loads((sdk / "python/pyproject.toml").read_text())["project"]
    node = json.loads((sdk / "typescript/package.json").read_text())
    prepare(Path(sys.argv[1]), Path(sys.argv[2]), python["version"], node["version"])
