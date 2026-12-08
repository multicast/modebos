#!/bin/bash
# Rewrite every timestamp to the build epoch (midnight UTC of the VERSION date),
# so two builds of the same version produce the same tree.
#
# Runs on the host against the built tree, after the last chrooted action:
# inside a chroot the engine mounts /dev /proc /run /sys /tmp and writes and
# removes /etc/resolv.conf and /usr/sbin/policy-rc.d, so the tree's own entries
# for those directories never receive the epoch. Passed the tree root there is
# nothing mounted over it and every entry is reachable, including the
# filesystems a disk target mounts inside the image.
#
# Usage: normalize-timestamps.sh TREE_ROOT
set -e

test -n "$SOURCE_DATE_EPOCH" || exit 0
root=${1:?usage: normalize-timestamps.sh TREE_ROOT}
export TZ=UTC

find "$root" -exec touch -h -d "@$SOURCE_DATE_EPOCH" -- {} +
