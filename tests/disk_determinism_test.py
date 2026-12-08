# SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later
"""Contract tests for the deterministic disk-image setup.

The acceptance gate compares the two artifacts that are byte-identical between
two builds — the root filesystem tarball and the container archive. The disk
image's guest tree is identical too, but the filesystem metadata written by mkfs
is not, so a qcow2 digest check would always fail. These tests pin the pieces
that must stay in place for the tree to be identical — dropping one reintroduces
build-time content that is invisible until a release's files change between
builds of the same VERSION.
"""

import hashlib
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
KVM = REPO / "mods" / "kvm"
OCI = REPO / "mods" / "oci"
ROOTFS = REPO / "mods" / "rootfs"
SCHEMES = sorted((KVM / "partition-schemes").glob("*.yaml"))
ASSEMBLE_MANIFEST = ROOTFS / "scripts" / "assemble-manifest.sh"


def partition_blocks(recipe: str) -> dict[str, str]:
    """Map partition name to its YAML block in an image-partition recipe."""
    blocks = re.split(r"\n\s+- name: ", recipe)[1:]
    return {block.split("\n", 1)[0].strip(): block for block in blocks}


class PartitionIdentifierTests(unittest.TestCase):
    """GPT, partition and filesystem identifiers must not change per build."""

    def test_every_partition_has_a_uuid5_identifier(self) -> None:
        for scheme in SCHEMES:
            text = scheme.read_text()
            self.assertIn("diskid:", text, scheme)
            blocks = partition_blocks(text)
            self.assertTrue(blocks, scheme)
            for name, block in blocks.items():
                for field in ("partuuid:", "fsuuid:"):
                    line = next(entry for entry in block.splitlines() if entry.strip().startswith(field))
                    self.assertIn("uuid5", line, f"{scheme.name} {name} {field}")

    def test_efi_boot_flag_and_automount_option_are_on_the_right_side(self) -> None:
        # The engine writes only a mountpoint's `options` into fstab and only a
        # partition's `flags` into the GPT. On the other side each is silently
        # dropped, so the ESP is neither marked bootable nor automounted.
        for scheme in SCHEMES:
            text = scheme.read_text()
            mountpoints = text[text.index("mountpoints:") : text.index("partitions:")]
            partitions = text[text.index("partitions:") :]
            self.assertIn("options: [x-systemd.automount]", mountpoints, scheme.name)
            self.assertIn("flags: [boot]", partitions, scheme.name)
            self.assertNotIn("flags:", mountpoints, scheme.name)
            self.assertNotIn("options:", partitions, scheme.name)

    def test_vfat_volume_id_is_32_bit_upper_hex(self) -> None:
        # mkfs.vfat and the engine's validation require 8 hex digits; blkid
        # spells the same serial XXXX-XXXX, so the value is upper case and the
        # target rewrites the fstab entry to add the dash.
        for scheme in SCHEMES:
            vfat = [b for b in partition_blocks(scheme.read_text()).values() if "fs: vfat" in b]
            self.assertTrue(vfat, scheme)
            for block in vfat:
                line = next(entry for entry in block.splitlines() if entry.strip().startswith("fsuuid:"))
                self.assertIn("trunc 8", line, scheme.name)
                self.assertIn("upper", line, scheme.name)


class CleanupTests(unittest.TestCase):
    """Build-unique state must be removed from both packed filesystems."""

    def test_ssh_host_keys_and_ldconfig_cache_are_removed(self) -> None:
        text = (ROOTFS / "scripts" / "clean-image.sh").read_text()
        self.assertIn("/etc/ssh/ssh_host_*", text)
        self.assertIn("/var/cache/ldconfig/aux-cache", text)

    def test_regenerated_host_keys_are_not_gated_on_first_boot(self) -> None:
        # Without this override sshd starts keyless: the distribution's
        # sshd-keygen.service checks ConditionFirstBoot, which is already false
        # because systemd machine-id setup wrote /etc/machine-id.
        override = KVM / "files/etc/systemd/system/sshd-keygen.service.d/10-generate-host-keys.conf"
        self.assertIn("ConditionFirstBoot=", override.read_text())


class SharedScriptTests(unittest.TestCase):
    """Determinism scripts are shared by reference, never copied per target.

    The disk target repeats the root filesystem's cleanup, normalization and
    manifest because its installs run after the tarball was packed. Two copies
    of one script would drift and reintroduce build-time content in only one
    artifact, so the disk recipe points at the root filesystem's files and no
    two recipe scripts may share a body.
    """

    def test_disk_target_runs_the_root_filesystem_scripts(self) -> None:
        text = (KVM / "target.yaml").read_text()
        for name in (
            "clean-image.sh",
            "normalize-timestamps.sh",
            "collect-manifest-info.sh",
            "assemble-manifest.sh",
        ):
            reference = f"../rootfs/scripts/{name}"
            self.assertIn(reference, text)
            # debos resolves a run script relative to its recipe file.
            self.assertTrue((KVM / reference).resolve().is_file(), reference)
            self.assertFalse((KVM / "scripts" / name).exists(), f"mods/kvm/scripts/{name} is a copy")

    def test_no_two_recipe_scripts_share_a_body(self) -> None:
        seen: dict[str, Path] = {}
        for path in sorted(REPO.glob("mods/*/scripts/*.sh")):
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            self.assertNotIn(digest, seen, f"{path} duplicates {seen.get(digest)}; reference one file")
            seen[digest] = path


class TimestampTests(unittest.TestCase):
    """Normalization must reach mounted filesystems and hidden mountpoints."""

    def test_normalization_walks_the_whole_tree_from_the_host(self) -> None:
        # A chrooted normalization cannot pin the directories the engine mounts
        # (/dev /proc /run /sys /tmp) or rewrites around every step (/etc,
        # /usr/sbin): the tree's own entries keep build time. Given the tree
        # root on the host, nothing is mounted over it and no entry is pruned.
        text = (ROOTFS / "scripts" / "normalize-timestamps.sh").read_text()
        self.assertIn('find "$root"', text)
        self.assertNotIn("-xdev", text)
        self.assertNotIn("-prune", text)

    def test_kvm_normalizes_after_every_write_and_unmasks_mountpoints(self) -> None:
        text = (KVM / "target.yaml").read_text()
        order = [
            "scripts/clean-image.sh",
            "Collect manifest sections",
            "scripts/normalize-timestamps.sh",
            "scripts/pin-hidden-timestamps.sh",
            "Create image manifest",
            "Convert image to qcow2",
        ]
        for earlier, later in zip(order, order[1:]):
            self.assertLess(text.index(earlier), text.index(later), f"{earlier} must precede {later}")

    def test_kvm_manifest_is_generated_from_the_packed_tree(self) -> None:
        # The manifest ships beside the image as its inventory of record, so it
        # must describe the tree that is converted to qcow2. Generated earlier it
        # listed the apt lists that cleanup deletes, carried pre-normalization
        # mtimes and omitted the files grub-install and the overlay add. The
        # listing itself is taken after the host-side pins, so /etc, /usr/sbin
        # and the mounted directories are recorded at the epoch.
        text = (KVM / "target.yaml").read_text()
        order = [
            "scripts/clean-image.sh",
            "scripts/normalize-timestamps.sh",
            "scripts/pin-hidden-timestamps.sh",
            "Create image manifest",
            "Convert image to qcow2",
        ]
        for earlier, later in zip(order, order[1:]):
            self.assertLess(text.index(earlier), text.index(later), f"{earlier} must precede {later}")

    def test_vfat_fstab_uuid_gets_its_dash(self) -> None:
        # Run the recipe's own sed expression against the line the engine
        # writes, options column included, so this pins the result rather than
        # the presence of two strings.
        text = (KVM / "target.yaml").read_text()
        expression = re.search(r"sed -i -E '([^']+)'", text)
        assert expression is not None
        with tempfile.TemporaryDirectory() as tmp:
            fstab = Path(tmp) / "fstab"
            fstab.write_text("UUID=BA870058\t/boot/efi\tvfat\tdefaults,x-systemd.automount\t0\t2\n")
            subprocess.run(["sed", "-i", "-E", expression.group(1), str(fstab)], check=True)
            self.assertEqual(
                fstab.read_text(),
                "UUID=BA87-0058\t/boot/efi\tvfat\tdefaults,x-systemd.automount\t0\t2\n",
            )


class ContainerDeterminismTests(unittest.TestCase):
    """The container layer is packed from the image, never from inside a chroot.

    debos writes /usr/sbin/policy-rc.d and a copy of the builder's
    /etc/resolv.conf into the tree for the duration of every chrooted action and
    exposes the container's /run, so a layer packed in one shipped that
    scaffolding and /run/host/<uuid> — build-host state in a published image,
    and why two archives of one VERSION differed in size and digest.
    """

    def test_oci_layer_is_packed_from_the_unpacked_rootfs(self) -> None:
        text = (OCI / "target.yaml").read_text()
        action = text[text.index('description: "Assemble OCI image layout"') :]
        action = action[: action.index('description: "Move OCI image archive')]
        self.assertNotIn("chroot: true", action)
        self.assertIn('tar -C "$root"', action)

    def test_oci_layer_keeps_xattrs_without_build_times(self) -> None:
        # Without --xattrs the layer drops ACLs and file capabilities (ping's
        # cap_net_raw), which the rootfs tarball preserves. --xattrs brings the
        # build-time atime/ctime PAX headers with it, so they must be deleted
        # again or two builds of one VERSION stop producing the same archive.
        text = (OCI / "target.yaml").read_text()
        layer = text[text.index('tar -C "$root"') : text.index("layer.tar")]
        self.assertIn("--xattrs ", layer)
        self.assertIn("--xattrs-include", layer)
        self.assertIn("--pax-option=delete=atime,delete=ctime", layer)

    def test_runtime_mountpoints_are_created_on_the_host(self) -> None:
        # A chroot gets the container runtime's private /run, so creating /run
        # there never reaches the image; the layer would ship whatever the base
        # had rather than the modes this target promises.
        text = (OCI / "target.yaml").read_text()
        action = text[text.index('"Recreate runtime mountpoint dirs"') : text.index('"Assemble OCI image layout"')]
        self.assertNotIn("chroot: true", action)
        self.assertIn('install -d -m 0755 "$ROOTDIR/run"', action)
        self.assertIn('install -d -m 1777 "$ROOTDIR/run/lock"', action)


class ManifestListingTests(unittest.TestCase):
    """The inventory names exactly the tree that is packed.

    It used to be generated inside a chroot, so it named the engine's
    /etc/resolv.conf and /usr/sbin/policy-rc.d — files the packed image does
    not ship — and recorded the mount time as the mtime of /, /etc, /usr/sbin
    and the mounted /dev /proc /run /sys /tmp. The listings are taken on the
    host now; only the sections that need the image's tooling stay chrooted.
    """

    def test_listing_runs_outside_the_chroot_and_collection_inside_it(self) -> None:
        for recipe in (ROOTFS / "target.yaml", KVM / "target.yaml"):
            for block in re.split(r"\n\s+- action: ", recipe.read_text()):
                if "assemble-manifest.sh" in block:
                    self.assertNotIn("chroot: true", block, recipe)
                if "collect-manifest-info.sh" in block:
                    self.assertIn("chroot: true", block, recipe)

    def test_listing_has_the_tree_metadata_and_no_sidecars(self) -> None:
        epoch = 1700000000
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp) / "root"
            (tree / "etc").mkdir(parents=True)
            (tree / "etc" / "passwd").write_text("root:x:0:0\n")
            (tree / "dev").mkdir()
            for name in ("env.txt", "dpkg-selections.txt", "manifest-info.txt", "manifest-tail.txt"):
                (tree / name).write_text("sidecar")
            (tree / "manifest-info.txt").write_text("=== Package Information ===\nINFO\n")
            (tree / "manifest-tail.txt").write_text("=== Disk Usage Summary ===\nTAIL\n")
            for path in tree.rglob("*"):
                os.utime(path, (epoch, epoch))
            os.utime(tree, (epoch, epoch))

            out = Path(tmp) / "manifest.txt"
            subprocess.run(["bash", str(ASSEMBLE_MANIFEST), str(tree), str(out)], check=True)
            text = out.read_text()

        # The tree's own mtimes, never the generation time.
        self.assertRegex(text, rf"(?m)^/etc\|\d+\|{epoch}\|")
        self.assertIn("/etc/passwd|11|", text)
        self.assertRegex(text, rf"(?m)^/etc/passwd\|11\|\d+\|{epoch}\|")
        self.assertRegex(text, rf"(?m)^/\|\d+\|{epoch}\|")
        # Source sidecars are not image content; the image supplies the rest.
        for name in ("env.txt", "dpkg-selections.txt", "manifest-info.txt", "manifest-tail.txt"):
            self.assertNotIn(name, text)
        self.assertIn("Total files: 1", text)
        self.assertIn("Total directories: 3", text)
        # Section order: packages and identity, then counts, then xattrs and usage.
        self.assertLess(text.index("INFO"), text.index("Total files"))
        self.assertLess(text.index("Total files"), text.index("TAIL"))


if __name__ == "__main__":
    unittest.main()
