<!-- SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com> -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# MoDebOs

Modular Debian OS Builder - `modebos` - is a Python-based tool that generates [debos](https://github.com/go-debos/debos) recipes on-the-fly to build Debian images. It uses a modular approach where different configurations are encapsulated in "mods" that can be composed together to create custom images.

`modebos` orchestrates the build process by:

- Resolving mod dependencies
- Generating debos shim files
- Building target image artifacts by executing `debos`

## Usage

```sh
./modebos [mods...] [targets...]
```

Positional arguments are mod names that must match `mods/*` directory names exactly. Any mod whose `meta.yaml` sets `type: target` is built as an image target; the `rootfs` target is always built first. Comma-separated mod names are NOT accepted - pass each mod separately.

### Options

- `-m, --list-mods` — list available mods and exit (note: this is NOT a mods flag)
- `-t, --list-targets` — list target mods and exit
- `-n, --dry-run` — resolve mods and generate shims without running debos
- `--reproducible` — keep the VERSION-dated snapshot.debian.org source list in the resulting image (requires a clean working tree; without it the image is repointed at the rolling upstream deb.debian.org mirror)
- `-v, --verbose` — print generated shims and stream debos output
- `-o, --output DIR` — artifact output directory (default `./artifacts`)
- `-s, --suite NAME` — Debian suite (default `testing`)
- `-a, --arch NAME` — architecture (default `amd64`)
- `-p, --param TARGET:KEY=VALUE` — pass target-specific parameter (e.g., `-p kvm:partition_scheme=podman`)
- `-h, --help` — show usage

With no arguments, help is printed and the run aborts. Unknown mod names abort with the list of available mods.

### Examples

```sh
# List available mods
./modebos --list-mods

# Build rootfs with selected mods
./modebos minbase server rootfs

# Build KVM image (builds rootfs first)
./modebos minbase server cloud kvm

# Build KVM image with Podman partitioning scheme
./modebos minbase server cloud kvm -p kvm:partition_scheme=podman

# Build OCI container image
./modebos minbase server oci

# Dry-run: resolve deps + generate shims, no debos execution
./modebos --dry-run -v minbase server kvm
```

### How it works

`modebos` resolves all mod dependencies (aborting on circular dependencies and `breaks` conflicts), generates a self-contained debos "shim" recipe per target, and runs `debos` to produce the artifacts. The `rootfs` target is built first (or reused from a matching stamped tarball) and every other target layers on top of that same rootfs.

Mod concepts, the dependency/conflict model, and artifact naming are documented in [`mods/README.md`](mods/README.md) — read it before composing your own mods.

## Build Artifacts

Generated files are placed in `./artifacts/` by default:

- Root filesystem tarballs (`*.tar.gz`), consumed by every other target as its base layer
- Target images, e.g. KVM `.raw`/`.img` files and OCI container archives (`*.tar.gz`)
- Shim YAML recipes, kept for debugging, plus a `.yaml.log` per build

`debos` is run from `artifacts/scratch/` with `--scratchsize 12G`; fakemachine backs that size with a sparse image in its own work directory, so only the output artifacts themselves live under `artifacts/` (the `scratch/` directory is the engine's empty working directory, not the disk image).

`artifacts/` is git-ignored. Filenames follow the scheme documented in [`mods/README.md`](mods/README.md#artifact-naming). The output directory is created if absent; an unusable path (for example a dangling symlink) fails with a hint instead of a traceback.

A rootfs tarball is reused by a later run only when its `<tarball>.stamp` sidecar still matches: same suite and architecture, and no file under `mods/` newer than the archive. A missing or mismatched stamp rebuilds it, so a stale archive is never layered into a target image or handed to `test-image`.

## Running an Image Locally

Building with the [`qemunet`](mods/qemunet/README.md) mod and the [`kvm`](mods/kvm/README.md) target produces a bootable qcow2 image configured for QEMU user-mode (SLIRP) networking. Run it with the `qemu.sh` helper in the repo root:

```sh
# Build a KVM image with QEMU user-mode networking (rootfs builds automatically)
./modebos qemunet kvm

# Boot the produced qcow2 (writes go to a temporary overlay, not the artifact)
./qemu.sh artifacts/modebos-<version>-qemunet-kvm[-<commit>].qcow2
```

`qemu.sh` starts `qemu-system-x86_64` with KVM, forwards guest SSH to a free host port, and removes the copy-on-write overlay on exit — the built image is never modified. It prints the SSH command to use, typically `ssh -p <port> debian@localhost`. The guest accepts key-only login, so it passes no credential: put your public key in `mods/debian/files/home/debian/.ssh/authorized_keys` (git-ignored) before building, or reach a freshly built image through `test-image`, which generates and injects a run key.

Optional arguments and environment:

- `./qemu.sh <qcow2> <mount-tag> [shared-dir]` — share a host directory into the guest over 9p, using `<shared-dir>` (default: the current directory) mounted under `<mount-tag>`. With no tag, an empty scratch share is mounted; the [`lab`](mods/lab/README.md) mod auto-mounts whatever tag it finds.
- `VM_CPU` (default `2`), `VM_MEMORY` in GB (default `1`), `SSH_PORT` (default: a free port).

Running requires host virtualization (KVM) and OVMF firmware at `/usr/share/qemu/OVMF.fd`.

## Testing an Image

A build only proves the image was assembled. `test-image` proves it actually
boots, brings up its services and is reachable — and it is what the Forgejo
workflow gates publication on:

```sh
# Build the lab image, then verify it end to end
./modebos lab kvm
./test-image artifacts/modebos-<version>-lab-kvm.qcow2 --mods lab
```

The whole acceptance gate — that build, the boot test, the container archive
check and the two reproducibility digest comparisons (root filesystem tarball
and container archive) — is one script,
`./scripts/accept-image.sh`, which every workflow delegates to so they cannot
drift apart. Under CI it builds into a RAM-backed directory (`GATE_RAM_ROOT`, default
`/run/zram/<user>/modebos`) and copies back only what a workflow uploads, so
repeated builds do not wear the system disk; a manual run builds into
`./artifacts`.

It boots the qcow2 under a temporary copy-on-write overlay, waits until the
guest accepts SSH as the default `debian` account, runs a fixed set of checks
inside the guest, and prints one line per check plus a `SUMMARY`:

- **base checks** (every image): SSH session, `MODEBOS_NAME`/`MODEBOS_VERSION`
  in `/etc/os-release`, no failed systemd units, the default account and its
  home, a default route;
- **mod checks** (only when the mod was requested): `cloud-init` for `cloud`,
  the QEMU guest agent for the `kvm` target, `/workspace` mounted over 9p for
  `ninep`, `/mnt/nine` mounted and `9p-boot` succeeded for `lab`.

Login is key-only: the verifier generates an ed25519 key pair for the run and
never holds a password. An image built with the `cloud` mod gets the public key
from a cloud-init NoCloud seed ISO at first boot; any other image gets it
injected with `virt-customize` into a disposable copy, and that copy boots
while the artifact stays untouched. Neither the image nor the verifier depends
on a shipped credential — images built without the `cloud` mod must have
`libguestfs-tools` on the host.

`--mods` takes the same mods you built with (their `include` graph is followed),
`--checks` narrows the mod checks, and `--timeout` (default 300 s) bounds the
whole run. `VM_CPU`/`VM_MEMORY` override the machine size. The artifact is
never written to: guest writes land in an overlay inside a hidden run-local
directory beside it that is removed on every exit path, while the guest console
log is kept and its path printed.

Before it starts anything, `test-image` checks the host can boot a machine at
all — `qemu-system-x86_64`, `qemu-img` and `ssh-keygen` on `PATH`, `xorriso`
(the seed ISO) or `virt-customize` (offline injection) depending on the image,
OVMF firmware at `/usr/share/qemu/OVMF.fd` (override with `VM_FIRMWARE`), and a
readable and writable `/dev/kvm`. A missing prerequisite is reported as a setup
error naming every absent item and exits 2, so a mis-provisioned host is not
mistaken for an image that never boots.

Exit status tells an operator what broke:

| Status | Meaning |
|--------|---------|
| `0` | guest came up and every executed check passed |
| `1` | a check failed (the image booted) |
| `2` | the guest never became reachable, the image is unusable, or a host prerequisite is missing |
| `3` | bad arguments |

Host dependencies, all checked up front: `qemu-system-x86`, `qemu-utils`,
`openssh-client`, `ovmf`, `xorriso` (or `libguestfs-tools` when the image has no
cloud-init), and a readable and writable `/dev/kvm`.

### Testing an OCI archive

A container archive cannot be booted, so it is verified structurally instead:

```sh
./modebos minbase server oci
./test-oci artifacts/modebos-<version>-oci.tar.gz --suite testing
```

`test-oci` extracts the archive and checks the layout marker, the index, every
referenced blob (existence, recorded size, content digest), each layer's diff
ID against its uncompressed bytes, and that the image reference names
`debian:<suite>`. It needs no container runtime and no privileges, and exits
`0` when every check passes, `1` when the archive is invalid, and `3` on bad
arguments. `--suite` is optional; without it any `debian:<suite>` reference is
accepted. Importing the archive with `podman load` stays a manual step.

## Modules

Mods are composable configurations that define targets and the content of the resulting images. The complete guide — how a build works, targets, `include`/`breaks` dependencies, and how artifacts get their names — plus the catalog of available mods, lives in [`mods/README.md`](mods/README.md).

## Verifying Without Building

A full build starts the engine's own VM, so it needs a virtualizable `/dev/kvm`
(group access for the caller) or user namespaces, and builds the root filesystem
as root inside that VM. A container without either fails at the rootfs stage.
That is not a privileged host: this project's CI runs the whole gate as an
unprivileged account in the `kvm` group with passwordless `apt-get` (see
[.forgejo/workflows/README.md](.forgejo/workflows/README.md)). Where no build can
run at all, recipes can be validated instead:

```sh
# Lint recipes (Go-template aware; plain yamllint chokes on {{ }})
python3 scripts/yamllint_check.py --strict -c .yamllint.yaml mods/oci/target.yaml

# Resolve mods + render shims
./modebos --dry-run -v minbase server kvm

# Validate one rendered shim with debos (use the filename printed above)
debos --dry-run -v -t rootfs:test.tar.gz artifacts/<shim-from-dry-run>.yaml

# Verifier contract tests (no boot, no KVM needed)
python3 -m unittest discover -s tests -p '*_test.py' -v
```

A build host that does run one, e.g. in a container, needs the acceleration
device passed through (`docker run --device=/dev/kvm`), not extra capabilities.

## Reproducible Builds

Version metadata comes from `VERSION`, a single ISO date (`YYYY-MM-DD`) at the repository root: `version` is that date as `YYYYMMDD`, and `commit` is the short git hash — or `wip` when the working tree is dirty. `SOURCE_DATE_EPOCH` is set to midnight UTC of the `VERSION` date and is used to make timestamps in the produced images reproducible.

Build-time APT sources are always pinned to the `snapshot.debian.org` archive for the `VERSION` date, written as an apt 2.7+ deb822 `.sources` file. By default the resulting image is then repointed at the rolling upstream `deb.debian.org` mirror, so it stays updatable; the build itself still packages against the pinned snapshot. Reproducibility therefore depends only on the `VERSION` date and the snapshot archive, not on the commit time.

Passing `--reproducible` keeps the snapshot-pinned source list in the resulting image as well. This requires a clean working tree: with a dirty tree a warning is printed on stderr and the flag is dropped — the image is built with rolling sources instead, so reproducibility is never silently claimed.

The root filesystem tarball and the container archive are byte-identical between two builds of the same `VERSION` on the same architecture. For the tarball, mtimes are rewritten to the epoch, the default user is password-locked so `/etc/shadow` holds no salted hash, the ldconfig auxiliary cache and the SSH host keys are dropped, and the tarball is sorted with PAX atime/ctime suppressed. For the archive, the layer is packed on the host from the unpacked root filesystem — not from inside a chroot, which would capture the builder's `resolv.conf`, debos' `policy-rc.d` and the container runtime's `/run` — with sorted, epoch-stamped members and gzip without a timestamp. The acceptance gate builds both twice and compares the two digest pairs to keep that true.

A kvm disk image is built from the same guest content: every disk, partition and filesystem identifier is derived from a fixed namespace plus the suite and architecture, timestamps are normalized across the mounted filesystems as well, and the generated fstab spells the vfat UUID the way mount expects. SSH host keys are removed at build time and regenerated by `sshd-keygen.service` on first boot. Two builds of one `VERSION` therefore produce identical guest file trees on every partition — members, contents, modes, ownership and mtimes. The images are still not byte-identical: `mkfs` writes per-build metadata that no build step controls (FAT creation times, the ext4 hash seed and write counters, the btrfs chunk-tree UUID and block placement); a `minbase kvm` raw image differed in 11799 of 91553 64 KiB chunks across two such builds. Compare qcow2 by tree, not by digest, and do not claim byte identity for it.

Every image also records its provenance in the standard `/etc/os-release` file, appended after the distribution's own fields:

```ini
MODEBOS_NAME="Modebos <PRETTY_NAME>"
MODEBOS_VERSION="<YYYY-MM-DD>"
MODEBOS_REPRODUCIBLE="<YYYYMMDD>T000000Z"
```

`<PRETTY_NAME>` is the base distribution's own `PRETTY_NAME` copied literally. `MODEBOS_VERSION` is the raw `VERSION` file content. `MODEBOS_REPRODUCIBLE` names the `snapshot.debian.org` timestamp the build was pinned to and is present only for reproducible builds; `MODEBOS_NAME` carries the `Reproducible` marker (`Modebos Reproducible <PRETTY_NAME>`) to match.

## Developer Notes

Developer-oriented guidance (mod layout, debos template quirks, pre-commit stages, verification loop) lives in `AGENTS.md`.
