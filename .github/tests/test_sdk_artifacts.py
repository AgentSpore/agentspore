"""Only the expected client packages can enter the downloadable artifact."""

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
from sdk_artifacts import prepare


class ClientArtifacts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.source = Path(temp.name)
        self.output = self.source / "verified"
        self.names = ("agentspore-1-py3-none-any.whl", "agentspore-1.tar.gz", "agentspore-sdk-2.tgz")

    def test_only_selected_files_and_matching_digests(self):
        for name in (*self.names, "unexpected.txt"):
            (self.source / name).write_bytes(name.encode())
        prepare(self.source, self.output, "1", "2")
        self.assertEqual({p.name for p in self.output.iterdir()}, {*self.names, "SHA256SUMS"})
        for name in self.names:
            digest = hashlib.sha256((self.output / name).read_bytes()).hexdigest()
            self.assertIn(f"{digest}  {name}\n", (self.output / "SHA256SUMS").read_text())

    def test_missing_empty_or_linked_package_fails_before_output(self):
        for name in self.names[:2]:
            (self.source / name).write_bytes(b"package")
        archive = self.source / self.names[-1]
        for kind in ("missing", "empty", "link"):
            with self.subTest(kind=kind):
                if kind == "empty":
                    archive.touch()
                if kind == "link":
                    archive.unlink()
                    archive.symlink_to(self.names[0])
                with self.assertRaises(ValueError):
                    prepare(self.source, self.output, "1", "2")
                self.assertFalse(self.output.exists())
