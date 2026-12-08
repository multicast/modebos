<!-- SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com> -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# kvm

KVM/QEMU platform target: builds a GPT-partitioned disk image (btrfs root, separate ext4 `/var/log`, EFI boot), installs `grub-efi`/`linux-image-amd64` plus `qemu-guest-agent`, and produces both `.raw` and qcow2, compressed, outputs. Depends on [cloud](../cloud/README.md).

## Partition Schemes

The kvm mod supports selectable partitioning schemes via the `--param` CLI option.

### Default Scheme

Default partitioning (no argument required):

- GPT partition table
- `/` on btrfs `root` (1024MB–100%)
- `/var/log` on ext4 `varlog` (256MB–1024MB)
- `/boot/efi` on vfat `efi` (0%–256MB, boot flag, automounted)

```bash
python3 modebos minbase server cloud kvm
```

### Podman Scheme

Partitioning for Podman with dedicated `/var/lib/containers`:

- GPT partition table
- `/` on btrfs `root` (1024MB–3072MB)
- `/var/log` on ext4 `varlog` (256MB–1024MB)
- `/var/lib/containers` on btrfs `containers` (3072MB–100%)
- `/boot/efi` on vfat `efi` (0%–256MB, boot flag, automounted)

```bash
python3 modebos minbase server cloud kvm -p kvm:partition_scheme=podman
```

### Custom Schemes

Partition schemes are stored as complete debos recipes in `mods/kvm/partition-schemes/`. To add a new scheme:

1. Create a new YAML file: `mods/kvm/partition-schemes/<name>.yaml`
2. Include `architecture:` and `actions:` with an `image-partition` action
3. Use Go template variables: `{{ .suite }}`, `{{ .version }}`, `{{ .commit }}`, `{{ .architecture }}`
4. Select it with: `-p kvm:partition_scheme=<name>`

Give every partition a deterministic identifier, or two builds of one `VERSION`
will produce different `/etc/fstab` entries: use `diskid` for the GPT disk,
`partuuid` per partition and `fsuuid` per filesystem, all derived from a fixed
namespace with the `uuid5` template function. A vfat volume identifier is
32-bit, so use `upper (trunc 8 (replace "-" "" (uuid5 ...)))`; the target
rewrites the generated fstab entry to the `XXXX-XXXX` form mount expects.
Put a partition's `flags` (the EFI `boot` flag) on the partition and its mount
`options` (the ESP automount) on the corresponding mountpoint: the engine reads
mountpoint options for fstab and partition flags for the GPT only, and silently
drops a field on the wrong side.

## Reproducibility

The target normalizes timestamps on the host after its last chrooted step, so
the directories the chroot mounted or rewrote are pinned too, then re-pins the
directories a mounted filesystem hides. Together with
the deterministic partition identifiers and the cleanup of package state and SSH
host keys, two builds of one `VERSION` produce identical guest file trees. The
images are not byte-identical: the FAT, ext4 and btrfs metadata that `mkfs`
creates still varies between builds, so compare qcow2 images by tree, not by
digest. Host keys ship absent and are regenerated on first boot by
`sshd-keygen.service`; an override in `files/` clears its first-boot condition,
which is already false because the machine ID was written during the build.
