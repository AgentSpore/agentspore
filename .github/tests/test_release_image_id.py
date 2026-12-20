"""Both Docker image stores must resolve the immutable output of this build only."""

import importlib.util
import io
import json
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

SCRIPT = Path(__file__).parents[1] / "scripts" / "release_image_id.py"
SPEC = importlib.util.spec_from_file_location("release_image_id", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
resolver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(resolver)

CONFIG = "sha256:" + "a" * 64
MANIFEST = "sha256:" + "b" * 64
BUILD = {"containerimage.config.digest": CONFIG, "containerimage.digest": MANIFEST}


class BuildIdentityTests(unittest.TestCase):
    def test_receipt_prints_only_resolved_id(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            redirect_stdout(io.StringIO()) as output,
        ):
            root = Path(folder)
            (root / "image.id").write_text(CONFIG + "\n")
            (root / "build.json").write_text(json.dumps({**BUILD, "extra": "private"}))
            with patch.object(resolver, "available", side_effect=[False, True]):
                self.assertEqual(resolver.main(root), 0)
            self.assertEqual(output.getvalue(), MANIFEST + "\n")

    def test_malformed_metadata_fails_without_echoing_input(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            redirect_stderr(io.StringIO()) as error,
        ):
            root = Path(folder)
            (root / "image.id").write_text(CONFIG)
            (root / "build.json").write_text("malformed input")
            self.assertEqual(resolver.main(root), 1)
            self.assertEqual(error.getvalue(), "release_images_image_id\n")

    def test_classic_store_uses_iid_without_fallback(self):
        with patch.object(resolver, "available", return_value=True) as inspect:
            self.assertEqual(resolver.resolve(CONFIG, {}), CONFIG)
            inspect.assert_called_once_with(CONFIG)

    def test_manifest_store_requires_matching_config(self):
        with patch.object(resolver, "available", side_effect=[False, True]) as inspect:
            self.assertEqual(resolver.resolve(CONFIG, BUILD), MANIFEST)
            self.assertEqual(
                [call.args[0] for call in inspect.call_args_list], [CONFIG, MANIFEST]
            )

    def test_no_guessing_from_tags_or_unrelated_builds(self):
        for build in (
            {},
            {**BUILD, "containerimage.config.digest": MANIFEST},
            {**BUILD, "containerimage.digest": "latest"},
        ):
            with (
                self.subTest(build=build),
                patch.object(resolver, "available", return_value=False) as inspect,
            ):
                with self.assertRaises(ValueError):
                    resolver.resolve(CONFIG, build)
                inspect.assert_called_once_with(CONFIG)

    def test_missing_manifest_is_rejected(self):
        with patch.object(resolver, "available", return_value=False):
            with self.assertRaises(ValueError):
                resolver.resolve(CONFIG, BUILD)

    def test_bad_iid_never_reaches_docker(self):
        with patch.object(resolver, "available") as inspect:
            with self.assertRaises(ValueError):
                resolver.resolve("--help", BUILD)
            inspect.assert_not_called()

    def test_inspection_requires_an_exact_match(self):
        result = subprocess.CompletedProcess([], 0, stdout=MANIFEST + "\n")
        with patch.object(subprocess, "run", return_value=result):
            self.assertFalse(resolver.available(CONFIG))
