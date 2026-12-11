# SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tests for ``test-oci``.

The container target is only trustworthy if its archive is a complete layout:
a missing blob, a stale size or a digest that does not match its file would
otherwise surface only when someone runs ``podman load``.  Each test builds a
synthetic OCI layout in a temporary directory, optionally corrupts one property,
and pins the verifier's verdict — no build, no container runtime, no privileges.
"""

import gzip
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "test-oci"

INDEX_MEDIA = "application/vnd.oci.image.index.v1+json"
MANIFEST_MEDIA = "application/vnd.oci.image.manifest.v1+json"
REF_ANNOTATION = "org.opencontainers.image.ref.name"


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60)


def write_blob(blobs: Path, data: bytes) -> tuple[str, int]:
    digest = hashlib.sha256(data).hexdigest()
    (blobs / digest).write_bytes(data)
    return digest, len(data)


def layer_tar() -> bytes:
    """One uncompressed layer with a single file, byte-stable for digesting."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        payload = b'MODEBOS_NAME="Modebos Debian"\n'
        info = tarfile.TarInfo("etc/os-release")
        info.size = len(payload)
        info.mtime = 0
        tar.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


class Fixture:
    """A minimal but valid OCI image layout, mutable before it is packed."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.layout = directory / "layout"
        self.blobs = self.layout / "blobs" / "sha256"
        self.blobs.mkdir(parents=True)
        self.layer = layer_tar()
        layer_hex, layer_size = write_blob(self.blobs, gzip.compress(self.layer, mtime=0))
        self.layer_hex = layer_hex
        self.config: dict[str, Any] = {
            "architecture": "amd64",
            "os": "linux",
            "created": "2026-10-16T00:00:00Z",
            "rootfs": {"type": "layers", "diff_ids": [f"sha256:{hashlib.sha256(self.layer).hexdigest()}"]},
            "history": [{"created": "2026-10-16T00:00:00Z", "created_by": "modebos oci target"}],
        }
        self.manifest: dict[str, Any] = {
            "schemaVersion": 2,
            "mediaType": MANIFEST_MEDIA,
            "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": "", "size": 0},
            "layers": [
                {
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": f"sha256:{layer_hex}",
                    "size": layer_size,
                }
            ],
        }
        self.write_config()
        self.write_manifest()
        (self.layout / "oci-layout").write_text(json.dumps({"imageLayoutVersion": "1.0.0"}) + "\n")
        self.write_index()

    def write_config(self, config: dict[str, Any] | None = None) -> None:
        data = json.dumps(config or self.config, indent=2).encode()
        digest, size = write_blob(self.blobs, data)
        self.manifest["config"] = {
            "mediaType": "application/vnd.oci.image.config.v1+json",
            "digest": f"sha256:{digest}",
            "size": size,
        }

    def write_manifest(self, manifest: dict[str, Any] | None = None) -> None:
        data = json.dumps(manifest or self.manifest, indent=2).encode()
        digest, size = write_blob(self.blobs, data)
        self.manifest_digest = f"sha256:{digest}"
        self.manifest_size = size

    def write_index(self, reference: str = "debian:testing") -> None:
        index = {
            "schemaVersion": 2,
            "mediaType": INDEX_MEDIA,
            "manifests": [
                {
                    "mediaType": MANIFEST_MEDIA,
                    "digest": self.manifest_digest,
                    "size": self.manifest_size,
                    "platform": {"architecture": "amd64", "os": "linux"},
                    "annotations": {REF_ANNOTATION: reference},
                }
            ],
        }
        (self.layout / "index.json").write_text(json.dumps(index, indent=2))

    def pack(self, name: str = "modebos-20261016-oci.tar.gz") -> Path:
        archive = self.directory / name
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(self.layout, arcname=".")
        return archive


class ValidArchiveTests(unittest.TestCase):
    """A well-formed archive passes; the suite pin is optional but enforced."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.fixture = Fixture(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_valid_archive_passes_every_check(self) -> None:
        result = run(str(self.fixture.pack()))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("SUMMARY pass=9 fail=0", result.stdout)
        self.assertIn("PASSED:", result.stdout)

    def test_matching_suite_pin_passes(self) -> None:
        result = run(str(self.fixture.pack()), "--suite", "testing")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_wrong_suite_pin_fails_the_reference_check(self) -> None:
        result = run(str(self.fixture.pack()), "--suite", "trixie")
        self.assertEqual(result.returncode, 1)
        self.assertIn("FAIL index.reference:", result.stdout)
        self.assertIn("debian:testing", result.stdout)

    def test_help_exits_zero(self) -> None:
        result = run("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("test-oci", result.stdout)


class BrokenArchiveTests(unittest.TestCase):
    """Each kind of corruption is reported by the check that owns it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.fixture = Fixture(Path(self._tmp.name))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def assert_fails(self, archive: Path, check: str, reason: str) -> None:
        result = run(str(archive))
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn(f"FAIL {check}:", result.stdout)
        self.assertIn(reason, result.stdout)
        self.assertIn("SUMMARY", result.stdout)

    def test_missing_blob_fails(self) -> None:
        (self.fixture.blobs / self.fixture.layer_hex).unlink()
        self.assert_fails(self.fixture.pack(), "layer.blobs", "missing blob")

    def test_size_mismatch_fails(self) -> None:
        self.fixture.manifest["layers"][0]["size"] += 1
        self.fixture.write_manifest()
        self.fixture.write_index()
        self.assert_fails(self.fixture.pack(), "layer.blobs", "blob size")

    def test_digest_mismatch_fails(self) -> None:
        blob = self.fixture.blobs / self.fixture.layer_hex
        blob.write_bytes(b"\0" * blob.stat().st_size)  # same size, wrong bytes
        self.assert_fails(self.fixture.pack(), "layer.blobs", "blob content")

    def test_diff_id_mismatch_fails(self) -> None:
        self.fixture.config["rootfs"]["diff_ids"] = ["sha256:" + "0" * 64]
        self.fixture.write_config()
        self.fixture.write_manifest()
        self.fixture.write_index()
        self.assert_fails(self.fixture.pack(), "config.diff-ids", "uncompressed sha256")

    def test_layout_version_must_match(self) -> None:
        (self.fixture.layout / "oci-layout").write_text(json.dumps({"imageLayoutVersion": "2.0.0"}))
        self.assert_fails(self.fixture.pack(), "layout.marker", "expected '1.0.0'")

    def test_unexpected_file_fails(self) -> None:
        (self.fixture.layout / "manifest.json").write_text("{}")
        self.assert_fails(self.fixture.pack(), "layout.files", "unexpected entries: manifest.json")

    def test_reference_must_name_the_debian_suite(self) -> None:
        self.fixture.write_index(reference="example:1")
        self.assert_fails(self.fixture.pack(), "index.reference", "expected 'debian:<suite>'")

    def test_corrupt_archive_is_a_failed_check(self) -> None:
        archive = self.fixture.directory / "corrupt.tar.gz"
        archive.write_bytes(b"not an archive")
        self.assert_fails(archive, "archive.readable", "")


class UsageTests(unittest.TestCase):
    """Bad invocation is a usage error, distinct from an invalid archive."""

    def test_missing_archive_argument_exits_usage(self) -> None:
        result = run()
        self.assertEqual(result.returncode, 3)
        self.assertIn("usage:", result.stderr)

    def test_nonexistent_archive_exits_usage(self) -> None:
        result = run("/nonexistent/image.tar.gz")
        self.assertEqual(result.returncode, 3)
        self.assertIn("not a regular file", result.stderr)


if __name__ == "__main__":
    unittest.main()
