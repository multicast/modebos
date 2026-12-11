#!/bin/bash
# SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com>
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Acceptance gate for a built image set: build, boot-test and validate exactly
# what a release publishes. It exists as one script because the workflow, the
# nightly bump and the matrix publisher all run it; inline copies would drift
# and one of them would eventually accept an image the others reject.
#
# Usage: scripts/accept-image.sh [MODS...]
#
# MODS selects what is built; with no arguments it gates the lab image set, the
# smoke selection the push/PR workflow and the version bump run. The publisher
# always passes the mods of one entry from images.yaml, so the published set has
# exactly one definition.
#
# GATE_OUTPUT names the output directory (default: ./artifacts). The publisher
# gives every entry its own directory so two entries can never overwrite each
# other's artifacts.
#
# Under CI the engine builds into a RAM-backed directory instead and copies back
# only the files the workflow uploads: repeated automated builds produce tens of
# gigabytes each, and the images should not wear the host disk. A manual run
# builds straight into GATE_OUTPUT.
set -euo pipefail
cd "$(dirname "$0")/.."

mods=("$@")
if [ ${#mods[@]} -eq 0 ]; then
  mods=(lab kvm oci)
fi
output="${GATE_OUTPUT:-artifacts}"

# GATE_RAM_ROOT is a runner provisioning concern, not something to paper over
# with mkdir -p: creating it would silently put the build on the disk the mount
# is meant to spare. Fail before building with the exact command that fixes it.
build_output="$output"
if [ -n "${CI:-}" ]; then
  ram_root="${GATE_RAM_ROOT:-/run/zram/$(id -un)/modebos}"
  if [ ! -d "$ram_root" ]; then
    echo "accept-image: $ram_root does not exist; create it first:" >&2
    echo "  sudo install -d -o $(id -un) -g $(id -gn) $ram_root" >&2
    exit 1
  fi
  if [ "$(stat -c %d "$ram_root")" = "$(stat -c %d "$PWD")" ]; then
    echo "accept-image: $ram_root is on the workspace filesystem; point GATE_RAM_ROOT at a separate mount" >&2
    exit 1
  fi
  build_output="$ram_root/$(printf '%s' "$output" | tr '/' '_')"
  # A leftover rootfs tarball from an earlier run would be reused as the stamp
  # when VERSION and mods match, so the gate would verify another commit's image.
  rm -rf "$build_output"
fi

# Artifacts are named `modebos-<version>-<label>-<target>`; the version is
# VERSION as YYYYMMDD. Address exactly what this run built: a glob would also
# match an older date, another selection, or leftovers from a crashed run.
marker=$(mktemp)
# A failing gate still uploads its console log, so that is copied back on every
# exit path; the image, the archive and the manifest sidecars only after the
# verdicts pass (the publisher reads those, not the raw or intermediate files).
copy_logs() {
  [ "$build_output" = "$output" ] && return 0
  [ -d "$build_output" ] || return 0
  mkdir -p "$output" || return 0
  find "$build_output" -maxdepth 1 -name '*-console-*.log' -exec cp -p -t "$output" {} +
}
trap 'copy_logs || true; rm -f "$marker"' EXIT

# One rootfs build serves every target in the selection.
./modebos -v -o "$build_output" "${mods[@]}"

mapfile -t images < <(find "$build_output" -maxdepth 1 -type f -name '*-kvm.qcow2' -newer "$marker" | sort)
mapfile -t archives < <(find "$build_output" -maxdepth 1 -type f -name '*-oci.tar.gz' -newer "$marker" | sort)
if [ ${#images[@]} -eq 0 ] && [ ${#archives[@]} -eq 0 ]; then
  echo "accept-image: no kvm or oci artifact was produced by: ${mods[*]}" >&2
  exit 1
fi

# A build only proves the image was assembled; this proves it boots, brings up
# its services and is reachable over SSH. Requested mods that have no check are
# ignored by test-image, so the whole selection can be passed through.
mods_list=$(IFS=,; echo "${mods[*]}")
for image in "${images[@]}"; do
  ./test-image "$image" --mods "$mods_list"
done

# test-oci takes exactly one archive; the output directory also holds the
# rootfs tarball, which the `-oci.tar.gz` find above excludes.
for archive in "${archives[@]}"; do
  ./test-oci "$archive" --suite testing
done

# The workflow uploads the disk image and the publisher packages the container
# archive plus its manifest sidecars, all from the workspace; copy exactly what
# a consumer reads out of the RAM-backed build directory. Tarballs, the raw
# image, stamps and scratch stay behind.
if [ "$build_output" != "$output" ]; then
  mkdir -p "$output"
  find "$build_output" -maxdepth 1 -type f \
    \( -name '*-kvm.qcow2' -o -name '*-oci.tar.gz' -o -name '*.manifest.txt' -o -name '*.dpkg-selections.txt' \) \
    ! -name '*-rootfs.*' -exec cp -p -t "$output" {} +
fi

# Two builds of the same VERSION must pack identical bytes, so a build that
# quietly reintroduces build-time state fails here instead of invalidating
# published digests later. Both artifacts that are claimed byte-identical are
# compared: the root filesystem tarball and the container archive. The disk
# image is not, because mkfs writes per-build metadata into it by design.
# Separate output directories are mandatory: with one directory the second build
# would reuse the first rootfs stamp (and its archive) and the digest comparison
# would compare a file with itself. These are built beside the image under CI so
# they never touch the host disk either.
repro_root=.
if [ "$build_output" != "$output" ]; then
  repro_root="$build_output"
fi
for dir in repro-check-1 repro-check-2; do
  rm -rf "${repro_root:?}/$dir"
  ./modebos --reproducible -o "$repro_root/$dir" minbase rootfs oci
done
for target in rootfs oci; do
  first=$(sha256sum "$repro_root"/repro-check-1/*-"$target"*.tar.gz | cut -d' ' -f1)
  second=$(sha256sum "$repro_root"/repro-check-2/*-"$target"*.tar.gz | cut -d' ' -f1)
  echo "reproducible $target digests: $first $second"
  test "$first" = "$second"
done
