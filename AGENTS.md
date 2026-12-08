# AGENTS.md - Development Guide

## Project Overview

`modebos` (Python) composes Debian images from reusable "mods". It resolves mod dependencies, generates a debos "shim" recipe, and runs `debos` to produce artifacts into `./artifacts/` by default. Each mod lives in `mods/<name>/` and is identified by the **directory name**.

## Documentation Layout

- `README.md` — user docs for `modebos`: CLI usage/options, build artifacts, verification loop, reproducible builds.
- `mods/README.md` — user docs about **mods**: how a build works (rootfs built first or reused, targets, what mods contribute), `include`/`breaks`, artifact naming, and the mod catalog.
- `.agents/skills/modebos-mods/SKILL.md` — contributor guide for **creating/updating mods**: scaffolding, recipe files, wiring, verification.
- This file — contributor notes on the *tool* itself (CLI, shim internals, git/versioning, pre-commit, environment). What the readmes or the mods skill cover is not repeated here.

## Running the Builder

Usage, options, and examples live in `README.md`. Dev-only gotchas:

- `--dry-run` still writes shims to `artifacts/` and prints them with `-v`; a real build additionally keeps `.yaml` logs.
- Without `CAP_SYS_ADMIN` (containers, CI), mmdebstrap fails at the rootfs stage; full builds require a privileged environment. See the README's verification section.

## Shim Recipes

- Shims are Go templates. `.suite`, `.architecture`, `.version`, `.version_date`, `.commit`, `.mods`, `.artifact_base`, and `.reproducible` are supplied by the shim's `variables:` block (which debos passes to the included recipe); `.rootfs` is supplied only via `-t`. debos does *not* propagate `-t` variables into recipes pulled in with `action: recipe`, so anything a target recipe reads must be listed in the shim `variables:` block. `.artifact_base` is the artifact name computed once by `artifact_name()`; target recipes use it for every filename they write (pack, manifest, image).
- A rootfs shim embeds an `mmdebstrap` pinned to the VERSION snapshot mirror, then writes the deb822 `.sources` file and runs `apt-get update`. Target shims start by `unpack`-ing the rootfs artifact, then include each resolved mod's `in-target.yaml`, then the target's own `target.yaml`.
- Shims are assembled with Python f-strings in the write-shim functions of `modebos`. To emit a literal `{{ .suite }}` from an f-string, concatenate a brace-half string (e.g. `"{{\n"`). Generated recipe includes sit at 2-space indent inside `actions:`.
- A mod that adds its own apt source must use a deb822 `.sources` file and must not re-create `/etc/apt/sources.list`.
- A run action's `script:` is resolved relative to the recipe file that declares it, nested `action: recipe` includes included, so a target can reuse another mod's script as `../<mod>/scripts/<name>` rather than keeping a copy (`mods/kvm/target.yaml` reuses the rootfs cleanup, normalization and manifest scripts that way). A test asserts the referenced file exists and that no two `mods/*/scripts/*.sh` share a body.
- A `command:` action runs with the working directory at the engine's scratch dir, not the recipe dir, so reference a shared script as `"$RECIPEDIR/<path>"` (that is how the host-side normalization and manifest assembly are called). `RECIPEDIR`, `ARTIFACTDIR`, `ROOTDIR`, `IMAGEMNTDIR` and `SOURCE_DATE_EPOCH` are in every action's environment; `command:` is what takes arguments, `script:` does not.

## Verification Loop

The build/test commands are in `README.md` ("Testing an Image", "Verification Without a Privileged Host"). Environment notes not in the README:

- `requirements.txt` is only `PyYAML`; the manual yamllint step also needs `pip install yamllint`.
- When validating a rendered shim with debos, only `rootfs` needs supplying via `-t` — it is not in the shim's `variables:` block.
- The whole CI gate is `./scripts/accept-image.sh` (build `lab kvm oci` by default, boot test, `test-oci`, two `--reproducible` builds of `minbase rootfs oci` whose rootfs tarball and container archive digests must each match). Pass mods to gate another selection and set `GATE_OUTPUT` to build into another directory. Under CI (`CI` set) the engine builds in `GATE_RAM_ROOT` (default `/run/zram/<user>/modebos`, provisioned on the runner) and copies the uploadable files back into `GATE_OUTPUT`; a missing RAM directory or one on the workspace filesystem fails before building.

## Version and Reproducibility

- `VERSION` (repo root, a single ISO date `YYYY-MM-DD`) is the strict source of truth: `version` = that date as `YYYYMMDD`, and the build-time APT mirror is pinned to `snapshot.debian.org/archive/debian/<YYYYMMDD>T000000Z/` (apt 2.7+ deb822 `.sources`) by a step in the rootfs shim. `commit` = short git hash, or `wip` when the tree is dirty.
- `mods/rootfs/target.yaml` repoints the resulting image at the rolling `deb.debian.org` mirror before packing, unless `--reproducible` is given (that recipe reads the `reproducible` debos variable, passed by `DebosRunner`).
- `--reproducible` requires a clean tree; on a dirty tree it is dropped with a warning. `SOURCE_DATE_EPOCH` = midnight UTC of the `VERSION` date — not the commit time. `mods/rootfs/scripts/clean-image.sh` clears machine-id/hostname, apt caches, logs, the ldconfig cache and `/etc/ssh/ssh_host_*` (regenerated at boot by `sshd-keygen.service`, whose `ConditionFirstBoot=` guard the override in `mods/kvm/files` clears — machine-id is already written, so sshd would otherwise start without keys). `mods/rootfs/scripts/normalize-timestamps.sh` then rewrites every mtime to the epoch; it runs on the host against the tree root after the last chrooted step, because inside a chroot the engine mounts `/dev`, `/proc`, `/run`, `/sys` and `/tmp` over the tree and writes and removes `/etc/resolv.conf` and `/usr/sbin/policy-rc.d`, leaving the tree's own entries at build time. On the host nothing is pruned and mounted filesystems are traversed, so every entry the manifest lists is the epoch's. The epoch reaches these steps because `DebosRunner` passes `-e SOURCE_DATE_EPOCH:<epoch>`; exporting it in the builder's own environment is not enough. The rootfs tarball is packed by a sorted-tar run action (not the engine's `pack` action) and the container layer by a host-side action (`mods/oci/target.yaml`), so two builds of one `VERSION` are byte-identical; the CI job checks both digests. Packing the layer inside a chroot captured the builder's `/etc/resolv.conf`, debos' `/usr/sbin/policy-rc.d` and the container runtime's `/run/host`, which is both build-host state and why the archives differed.
- Disk targets are deterministic by construction: `mods/kvm/partition-schemes/*.yaml` derive `diskid` and every `partuuid`/`fsuuid` with debos' `uuid5` from one fixed namespace and a `<suite>-<architecture>-<part>` name. The vfat `fsuuid` must be 8 uppercase hex digits (`upper (trunc 8 (replace "-" "" (uuid5 ...)))`), and `mods/kvm/target.yaml` respells the generated `/etc/fstab` line as `XXXX-XXXX` with sed, because the engine writes the raw value verbatim and mount does not resolve `UUID=BA870058`.
- `mods/kvm/scripts/pin-hidden-timestamps.sh` re-pins on the host the mountpoint directories whose root-filesystem entries a mounted filesystem shadows (`/var/log`, `/boot/efi`, `/var/lib/containers`, via a second mount of the root device). The shared host-side normalization already covers `/etc` and `/usr/sbin`, which the chroot teardown used to bump. The disk target references the root filesystem's cleanup, normalization and manifest scripts (`../rootfs/scripts/…`) instead of copying them; a copy would drift and reintroduce build-time content in one artifact only.
- Two builds of one `VERSION` therefore produce identical guest file trees (members, content, modes, owners, mtimes) but not identical raw/qcow2 bytes: mkfs records per-build metadata (FAT creation times, ext4 hash seed and write counters, btrfs chunk-tree UUID and block placement). The container archive has no filesystem layer, so it is byte-identical and checked.

## Pre-commit

`default_stages: [pre-commit]` applies to **all** hooks, so `mypy --strict --ignore-missing-imports` and bandit (`--recursive`, `.bandit.yaml`) run on every commit alongside the fast auto-fixers (black `--line-length=123`, ruff `--fix`, Go-template-aware yamllint, markdownlint `--fix`, shellcheck `--severity=style -e SC1090`, JSON/TOML/XML checks). No pre-push hook is installed by default.

Run them without committing:

```bash
pre-commit run --all-files                        # everything, incl. mypy + bandit
pre-commit run mypy bandit                        # slow checks only
```

Unit tests live in `tests/` and run without privileges (`python3 -m unittest discover -s tests -p '*_test.py' -v`); `tests/builder_cli_test.py` pins the CLI contract (discovery, dry-run, rootfs reuse, output-directory errors), `tests/image_boot_test.py` the verifier's, `tests/oci_archive_test.py` the container archive checker's, and `tests/disk_determinism_test.py` the deterministic disk-image setup (uuid5 identifiers, cleanup, normalization order, fstab respell) plus the manifest contract (listings taken on the host, tree mtimes and sizes recorded, no sidecars or chroot scaffolding listed); the README's dry-run loop and `test-image`/`test-oci` cover the rest.
