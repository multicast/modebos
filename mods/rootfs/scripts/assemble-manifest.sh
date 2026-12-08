#!/bin/bash
# Assemble the manifest from the host's view of the built tree, so the
# inventory is exactly the tree that is packed or converted: the chroot's
# resolv.conf, policy-rc.d and mounted /dev /proc /run /sys /tmp are absent,
# and every recorded mtime is the tree's own.
#
# Package and system identity, xattrs and disk usage come from
# collect-manifest-info.sh, which runs inside the image because they need the
# image's dpkg, os-release and tools.
#
# Usage: assemble-manifest.sh TREE_ROOT MANIFEST_FILE
set -e

root=${1:?usage: assemble-manifest.sh TREE_ROOT MANIFEST_FILE}
out=${2:?usage: assemble-manifest.sh TREE_ROOT MANIFEST_FILE}

excluded=(
    -not -path './env.txt'
    -not -path './dpkg-selections.txt'
    -not -path './manifest-info.txt'
    -not -path './manifest-tail.txt'
)
# Pseudo-filesystems, temporary, cache and log directories are excluded below
# their top-level entry, whose own row stays: the directories themselves ship.
pruned=(
    -not -path './proc/*'
    -not -path './sys/*'
    -not -path './dev/*'
    -not -path './run/*'
    -not -path './tmp/*'
    -not -path './var/tmp/*'
    -not -path './var/cache/*'
    -not -path './var/log/*'
)
# Paths are printed relative to the tree root; `./x` is the image's `/x` and
# the root itself is `.`. Only the leading path component is rewritten.
strip_root=(sed -e 's|^\.\||/\||' -e 's|^\./|/|')
# owner:group are numeric IDs: stat would resolve names through the build
# host's passwd, which is not the image's.
metadata='%n|%s|%a|%Y|%u:%g'

count() {
    ( cd "$root" && find . "${pruned[@]}" "$@" "${excluded[@]}" | wc -l )
}

{
    echo "=== File System Manifest ==="
    echo "Generated on: $(date)"
    echo "Hostname: $(hostname)"
    echo ""

    echo "=== Complete File Listing ==="
    ( cd "$root" && find . "${pruned[@]}" -type f "${excluded[@]}" \
        -exec stat -c "$metadata" {} + | "${strip_root[@]}" | sort )

    echo ""
    echo "=== Directory Structure ==="
    ( cd "$root" && find . "${pruned[@]}" -type d \
        -exec stat -c '%n|%a|%Y|%u:%g' {} + | "${strip_root[@]}" | sort )

    echo ""
    cat "$root/manifest-info.txt"

    echo ""
    echo "=== File Counts ==="
    echo "Total files: $(count -type f)"
    echo "Total directories: $(count -type d)"

    echo ""
    cat "$root/manifest-tail.txt"
} > "$out"
