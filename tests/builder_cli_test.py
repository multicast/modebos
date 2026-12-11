# SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tests for the ``modebos`` command line.

Two properties here protect the build-and-test gate: a stale rootfs archive
must never be reused silently (a boot test would then validate an image that
was not built from the current sources), and an unusable output directory must
fail with a message instead of a traceback.  Everything runs in dry-run mode,
so no privileges and no debos are needed.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "modebos"
MODS = REPO / "mods"
VERSION = (REPO / "VERSION").read_text().strip().replace("-", "")


def run(*args: str, timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=timeout, cwd=REPO)


def dry_run(output_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return run("--dry-run", "--output", str(output_dir), *args)


def rootfs_artifact(output_dir: Path) -> str:
    """Rootfs archive name for this checkout, taken from the generated shim."""
    shims = sorted(output_dir.glob("*-rootfs.yaml"))
    assert shims, "dry run did not generate a rootfs shim"
    return shims[0].name.removesuffix(".yaml") + ".tar.gz"


class DiscoveryTests(unittest.TestCase):
    """Discovery flags and request validation are the CLI's cheapest contract."""

    def test_list_mods_is_sorted(self) -> None:
        result = run("--list-mods")
        self.assertEqual(result.returncode, 0)
        names = result.stdout.splitlines()
        self.assertEqual(names, sorted(names))
        self.assertIn("rootfs", names)

    def test_list_targets_is_sorted(self) -> None:
        result = run("--list-targets")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.splitlines(), ["kvm", "oci", "rootfs"])

    def test_unknown_mod_exits_one(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = dry_run(Path(tmp), "no-such-mod")
            self.assertEqual(result.returncode, 1)
            self.assertIn("unknown mod 'no-such-mod'", result.stdout)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_no_mods_prints_help_and_exits_one(self) -> None:
        result = run()
        self.assertEqual(result.returncode, 1)
        self.assertIn("usage:", result.stdout)


class DryRunTests(unittest.TestCase):
    """Dry run is the only privilege-free surface of a build."""

    def test_dry_run_writes_shims_and_never_invokes_the_engine(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp)
            result = dry_run(output_dir, "minbase", "oci")
            self.assertEqual(result.returncode, 0)
            self.assertIn("=== Build complete ===", result.stdout)
            self.assertIn("[DRY RUN] Would run: debos", result.stdout)
            self.assertTrue((output_dir / f"modebos-{VERSION}-oci.yaml").is_file())
            self.assertTrue((output_dir / f"modebos-{VERSION}-rootfs.yaml").is_file())

    def test_dry_run_passes_the_build_epoch_to_the_engine(self) -> None:
        """Chrooted steps only see the epoch if the runner passes it explicitly."""
        with tempfile.TemporaryDirectory() as tmp:
            result = dry_run(Path(tmp), "minbase", "oci")
            self.assertEqual(result.returncode, 0)
            epoch = int(datetime.strptime(VERSION, "%Y%m%d").replace(tzinfo=timezone.utc).timestamp())
            self.assertIn(f"-e SOURCE_DATE_EPOCH:{epoch}", result.stdout)

    def test_dry_run_does_not_claim_a_built_rootfs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            output_dir = Path(tmp)
            self.assertEqual(dry_run(output_dir, "minbase", "oci").returncode, 0)
            self.assertEqual(list(output_dir.glob("*.stamp")), [])

    def test_repeated_param_keeps_the_last_value(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = dry_run(
                Path(tmp),
                "minbase",
                "kvm",
                "-p",
                "kvm:partition_scheme=default",
                "-p",
                "kvm:partition_scheme=podman",
            )
            self.assertEqual(result.returncode, 0)
            shims = sorted(Path(tmp).glob("*-kvm.yaml"))
            self.assertEqual(len(shims), 1)
            self.assertIn("partition_scheme: podman", shims[0].read_text())


class RootfsReuseTests(unittest.TestCase):
    """Reuse must require proof that the archive matches this exact request."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.output_dir = Path(self._tmp.name)
        dry_run(self.output_dir, "minbase", "oci")  # writes the rootfs shim
        self.rootfs_file = rootfs_artifact(self.output_dir)
        (self.output_dir / self.rootfs_file).write_bytes(b"fake rootfs archive")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _build(self, *args: str) -> str:
        result = dry_run(self.output_dir, *args)
        self.assertEqual(result.returncode, 0)
        return result.stdout

    def test_artifact_without_stamp_is_rebuilt(self) -> None:
        stdout = self._build("minbase", "oci")
        self.assertIn("=== Building rootfs", stdout)
        self.assertNotIn("Reusing rootfs", stdout)

    def test_matching_stamp_reuses_rootfs_and_still_builds_targets(self) -> None:
        (self.output_dir / (self.rootfs_file + ".stamp")).write_text("suite=testing\narch=amd64\n")
        stdout = self._build("minbase", "oci")
        self.assertIn(f"Reusing rootfs archive: {self.rootfs_file}", stdout)
        self.assertNotIn("=== Building rootfs", stdout)
        self.assertIn("=== Building oci", stdout)

    def test_suite_change_invalidates_the_archive(self) -> None:
        (self.output_dir / (self.rootfs_file + ".stamp")).write_text("suite=testing\narch=amd64\n")
        stdout = self._build("-s", "trixie", "minbase", "oci")
        self.assertIn("=== Building rootfs", stdout)

    def test_arch_change_invalidates_the_archive(self) -> None:
        (self.output_dir / (self.rootfs_file + ".stamp")).write_text("suite=testing\narch=amd64\n")
        stdout = self._build("-a", "arm64", "minbase", "oci")
        self.assertIn("=== Building rootfs", stdout)

    def test_newer_recipe_invalidates_the_archive(self) -> None:
        stamp = self.output_dir / (self.rootfs_file + ".stamp")
        stamp.write_text("suite=testing\narch=amd64\n")
        touched = MODS / "minbase" / "meta.yaml"
        original = touched.stat().st_mtime
        try:
            os.utime(touched, (stamp.stat().st_mtime + 60, stamp.stat().st_mtime + 60))
            stdout = self._build("minbase", "oci")
        finally:
            os.utime(touched, (original, original))
        self.assertIn("=== Building rootfs", stdout)


class OutputDirectoryTests(unittest.TestCase):
    """An unusable output directory is a setup error, not a crash."""

    def test_dangling_symlink_fails_with_a_hint(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            link = Path(tmp) / "artifacts"
            target = Path(tmp) / "absent"
            link.symlink_to(target)
            result = dry_run(link, "minbase", "oci")
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
            self.assertIn(f"cannot use output directory {link}", result.stderr)
            self.assertIn("Hint: create it first", result.stderr)
            # The hint must name the link's real target; creating the link itself
            # fails exactly like the mkdir that just failed.
            self.assertIn(f" {target.resolve()}", result.stderr)


if __name__ == "__main__":
    unittest.main()
