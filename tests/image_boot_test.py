# SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tests for the ``test-image`` boot verifier.

The verifier's value is its exit status: a caller gates publication on it, so
argument misuse, an image that never boots, and a failed in-guest check must
stay distinguishable.  It also holds the only credential in the gate, so its
key-only access contract is pinned here.  Booting a real image is exercised by
CI against the built lab image; these tests pin everything that needs no boot.

Run with ``python3 -m unittest discover -s tests -p '*_test.py' -v`` (the
``*_test.py`` name is required by the pre-commit hook).  The setup-error paths
(a bogus ``VM_FIRMWARE``, an empty ``PATH``) and key-only access with the seed
contents are pinned the same way, without booting anything.
"""

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "test-image"


def load_module() -> types.ModuleType:
    """Import the extensionless verifier so its contract can be pinned directly."""
    loader = importlib.machinery.SourceFileLoader("test_image", str(SCRIPT))
    spec = importlib.util.spec_from_loader("test_image", loader)
    if spec is None:
        raise RuntimeError("test-image cannot be loaded as a module")
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def run(*args: str, timeout: int = 60, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env={**os.environ, **(env or {})},
    )


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class UsageTests(unittest.TestCase):
    """Argument handling: usage status 3, help status 0, nothing booted."""

    def test_help_exits_zero(self) -> None:
        result = run("--help")
        self.assertEqual(result.returncode, 0)
        self.assertIn("test-image", result.stdout)

    def test_no_image_exits_usage(self) -> None:
        result = run()
        self.assertEqual(result.returncode, 3)
        self.assertIn("usage:", result.stderr)

    def test_missing_image_exits_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = run(str(Path(tmp) / "absent.qcow2"))
        self.assertEqual(result.returncode, 3)
        self.assertIn("not a regular file", result.stderr)

    def test_unknown_mod_exits_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "image.qcow2"
            image.write_bytes(b"placeholder")
            result = run(str(image), "--mods", "no-such-mod")
        self.assertEqual(result.returncode, 3)
        self.assertIn("unknown mod", result.stderr)

    def test_unknown_check_exits_usage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "image.qcow2"
            image.write_bytes(b"placeholder")
            result = run(str(image), "--checks", "no.such.check")
        self.assertEqual(result.returncode, 3)
        self.assertIn("unknown check", result.stderr)


class HostRequirementTests(unittest.TestCase):
    """A host that cannot boot a machine is reported as setup, not as a bad image."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.image = Path(self._tmp.name) / "image.qcow2"
        self.image.write_bytes(b"placeholder")

    def test_missing_firmware_is_a_setup_error(self) -> None:
        firmware = Path(self._tmp.name) / "absent.fd"
        result = run(str(self.image), env={"VM_FIRMWARE": str(firmware)})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot boot a machine", result.stderr)
        self.assertIn(f"OVMF firmware not found at {firmware}", result.stderr)
        self.assertIn("VM_FIRMWARE", result.stderr)

    def test_missing_tools_are_a_setup_error(self) -> None:
        result = run(str(self.image), env={"PATH": self._tmp.name})
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("cannot boot a machine", result.stderr)
        self.assertIn("required command not found: qemu-system-x86_64", result.stderr)


class ReadinessTimeoutTests(unittest.TestCase):
    """A guest that boots but never answers is unreachable, and never a failure.

    The deadline branch only fires when the machine stays up while ``ssh`` keeps
    failing — the case a broken image does not cover, because a broken image makes
    qemu exit and the wait ends on that instead. Booting such an image needs a VM
    whose sshd never starts, so the wait and the exit path are pinned here.
    """

    class Machine:
        """Stand-in for the qemu process: stays up, so only the deadline ends the wait."""

        def __init__(self) -> None:
            self.returncode: int | None = None

        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            self.returncode = 0

        def wait(self, timeout: float | None = None) -> int:
            return 0

    def setUp(self) -> None:
        self.module = load_module()

    def test_expired_deadline_reports_the_guest_unreachable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # A shell that never authenticates, exactly like a guest whose sshd
            # is down: every probe exits non-zero.
            ssh = Path(tmp) / "ssh"
            ssh.write_text("#!/bin/sh\nexit 255\n")
            ssh.chmod(0o755)
            setattr(self.module, "POLL_INTERVAL", 0.01)
            path = os.environ["PATH"]
            os.environ["PATH"] = f"{tmp}:{path}"
            try:
                reason = self.module.wait_for_guest(22, self.Machine(), time.monotonic() + 0.1, Path(tmp) / "key")
            finally:
                os.environ["PATH"] = path
        self.assertEqual(reason, "the guest did not become reachable before the deadline")

    def test_readiness_probe_is_bounded_by_the_deadline(self) -> None:
        # A probe allowed the full command timeout would overrun the whole-run
        # deadline by that much, so it is clamped like the in-guest checks.
        module = self.module
        setattr(module, "COMMAND_TIMEOUT", 30.0)
        setattr(module, "POLL_INTERVAL", 0.01)
        with mock.patch.object(module.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 30.0)) as run:
            reason = module.wait_for_guest(22, self.Machine(), time.monotonic() + 0.1, Path("/tmp/key"))
        self.assertEqual(reason, "the guest did not become reachable before the deadline")
        self.assertLessEqual(run.call_args.kwargs["timeout"], 1.0)

    def test_unreachable_guest_exits_2_before_any_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "image.qcow2"
            image.write_bytes(b"placeholder")
            setattr(self.module, "host_problems", lambda mods: [])
            setattr(self.module, "make_run_key", lambda path: path)
            setattr(self.module, "customize_copy", lambda overlay, key: None)
            setattr(self.module, "wait_for_guest", lambda *args: "the guest did not become reachable before the deadline")
            setattr(
                self.module,
                "subprocess",
                types.SimpleNamespace(
                    DEVNULL=subprocess.DEVNULL,
                    CalledProcessError=subprocess.CalledProcessError,
                    run=lambda *args, **kwargs: types.SimpleNamespace(returncode=0),
                    Popen=lambda *args, **kwargs: self.Machine(),
                ),
            )
            stdout, stderr = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                status = self.module.main([str(image), "--mods", "minbase"])

            # Unreachable (2), not a failed check (1): nothing was verified.
            self.assertEqual(status, self.module.EXIT_UNREACHABLE)
            self.assertIn("UNREACHABLE", stderr.getvalue())
            self.assertNotIn("SUMMARY", stdout.getvalue(), "no check may run before readiness")
            self.assertIn("Console log:", stderr.getvalue())

            leftovers = sorted(p.name for p in Path(tmp).iterdir() if p.name != image.name)
            self.assertEqual([n for n in leftovers if not n.endswith(".log")], [], "overlay was not removed")
            self.assertTrue(any(name.endswith(".log") for name in leftovers), leftovers)


def can_boot() -> bool:
    """A real machine also needs the acceleration device and the firmware file."""
    firmware = os.environ.get("VM_FIRMWARE", "/usr/share/qemu/OVMF.fd")
    return os.access("/dev/kvm", os.R_OK | os.W_OK) and Path(firmware).is_file()


@unittest.skipUnless(
    shutil.which("qemu-img") and shutil.which("xorriso") and can_boot(),
    "qemu-img, xorriso, /dev/kvm and OVMF are required to attempt a boot",
)
class BrokenImageTests(unittest.TestCase):
    """A broken image must fail fast, leave the artifact alone and keep the log."""

    def test_broken_image_is_unreachable_and_cleans_up(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "broken.qcow2"
            image.write_bytes(os.urandom(4096))
            before = sha256(image)

            # The cloud mod selects the seed path, so this exercises the ISO
            # alongside the machine without needing a bootable guest.
            result = run(str(image), "--timeout", "20", "--mods", "cloud")

            # Exit 2, not 1: the guest never came up, no check ran and failed.
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("UNREACHABLE", result.stderr)
            self.assertIn("NoCloud seed", result.stdout)
            self.assertEqual(sha256(image), before, "the artifact must never be written to")

            # The overlay must not sit beside the image: a crashed run would
            # otherwise leave a qcow2 that the workflow's upload glob collects.
            overlay = next(line.split(": ", 1)[1] for line in result.stdout.splitlines() if line.startswith("Overlay: "))
            self.assertNotEqual(Path(overlay).parent, image.parent, overlay)

            leftovers = sorted(p.name for p in Path(tmp).iterdir() if p.name != image.name)
            self.assertEqual([n for n in leftovers if not n.endswith(".log")], [], "overlay was not removed")
            self.assertTrue(any(name.endswith(".log") for name in leftovers), leftovers)


class CredentialTests(unittest.TestCase):
    """Key-only access: the run key is generated, delivered and never a password."""

    def setUp(self) -> None:
        self.module = load_module()

    def test_password_authentication_is_never_offered(self) -> None:
        self.assertIn("PreferredAuthentications=publickey", self.module.SSH_OPTS)
        self.assertIn("PasswordAuthentication=no", self.module.SSH_OPTS)
        command = self.module.ssh_command(22, "true", Path("/run/key"))
        self.assertNotIn("sshpass", command)
        self.assertIn("-i", command)
        self.assertNotIn("pubkeyauthentication=no", " ".join(command).lower())

    def test_a_fresh_key_pair_is_generated_per_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            first = self.module.make_run_key(Path(tmp) / "one")
            second = self.module.make_run_key(Path(tmp) / "two")
            self.assertTrue(Path(f"{first}.pub").read_text().startswith("ssh-ed25519 "))
            self.assertIn("PRIVATE KEY", first.read_text())
            self.assertNotEqual(first.read_text(), second.read_text(), "each run needs its own key")

    @unittest.skipUnless(shutil.which("xorriso"), "xorriso is required to build a NoCloud seed")
    def test_seed_carries_the_run_key_and_disables_password_login(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            seed_dir = Path(tmp) / "seed"
            seed_dir.mkdir()
            iso = self.module.write_seed(seed_dir, "ssh-ed25519 AAAA test-run\n")

            user_data = (seed_dir / "user-data").read_text()
            self.assertIn("ssh_authorized_keys:\n      - ssh-ed25519 AAAA test-run", user_data)
            self.assertIn("ssh_pwauth: false", user_data)
            # cloud-init only finds the seed by label, not by filename.
            volume = subprocess.run(
                ["xorriso", "-indev", str(iso), "-pvd_info"], capture_output=True, text=True, check=True
            )
            self.assertIn("cidata", volume.stdout.lower())


@unittest.skipUnless(
    shutil.which("qemu-img") and shutil.which("virt-customize") and can_boot(),
    "qemu-img, virt-customize, /dev/kvm and OVMF are required to attempt a boot",
)
class OfflineCustomizationTests(unittest.TestCase):
    """A non-cloud image is reached through a customized disposable copy."""

    def test_customization_failure_leaves_the_artifact_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            image = Path(tmp) / "broken.qcow2"
            image.write_bytes(os.urandom(4096))
            before = sha256(image)

            result = run(str(image), "--timeout", "60")

            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn("virt-customize copy", result.stdout)
            self.assertIn("could not prepare the machine", result.stderr)
            self.assertEqual(sha256(image), before, "the artifact must never be written to")
            leftovers = sorted(p.name for p in Path(tmp).iterdir() if p.name != image.name)
            self.assertEqual([n for n in leftovers if not n.endswith(".log")], [], "overlay was not removed")


class DebianModTests(unittest.TestCase):
    """The default account ships no password; access is key-only."""

    def test_default_account_has_no_password(self) -> None:
        script = (REPO / "mods" / "debian" / "scripts" / "debian.sh").read_text()
        self.assertNotIn("chpasswd", script)
        self.assertNotIn("$6$", script)
        self.assertIn("--disabled-password", script)


if __name__ == "__main__":
    unittest.main()
