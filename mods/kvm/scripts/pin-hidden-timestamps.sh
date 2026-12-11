#!/bin/bash
# Pin the directory timestamps that the host-side normalization cannot reach: a
# mounted filesystem shadows the root filesystem's own entry, so touching the
# path pins the child filesystem instead. Deferred to a second host-side action
# that mounts the root device again: the child mounts are attached to the
# original path only.
set -e

test -n "$SOURCE_DATE_EPOCH" || exit 0
test -n "$IMAGEMNTDIR" || exit 0

# If the root device cannot be mounted again, the mountpoint entries keep their
# build time; that is a smaller loss than failing an otherwise valid build.
if source=$(findmnt -no SOURCE --mountpoint "$IMAGEMNTDIR") && [ -n "$source" ]; then
  underlay=$(mktemp -d)
  if mount "$source" "$underlay"; then
    for dir in var/log boot/efi var/lib/containers; do
      test -d "$underlay/$dir" && touch -h -d "@$SOURCE_DATE_EPOCH" "$underlay/$dir"
    done
    umount "$underlay"
  fi
  rmdir "$underlay"
fi
