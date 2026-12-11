#!/bin/bash
# Collect the manifest sections that only the image's own tooling can produce:
# the environment, package selections, package and system identity, the ping
# binary's extended attributes and the disk usage.
#
# The file and directory listings are not taken here but by the host-side
# assemble-manifest.sh. A chroot writes /etc/resolv.conf and
# /usr/sbin/policy-rc.d and mounts /dev /proc /run /sys /tmp, so a listing
# taken inside one named files the packed image does not ship and recorded the
# mount time as those directories' mtime instead of the tree's.

env | sort > /env.txt
dpkg --get-selections >> /dpkg-selections.txt

{
    echo "=== Package Information ==="
    dpkg-query -W --showformat='${Package}\t${Version}\t${Architecture}\n' | sort

    echo ""
    echo "=== System Information ==="
    uname -a
    echo "Kernel version: $(uname -r)"
    echo "Distribution: $(cat /etc/os-release | grep PRETTY_NAME | cut -d= -f2 | tr -d '"')"
} > /manifest-info.txt

{
    echo "=== Extended Attributes of /usr/bin/ping ==="
    if [ -f /usr/bin/ping ]; then
        echo "File: /usr/bin/ping"
        echo "Extended attributes:"
        getfattr -d /usr/bin/ping 2>/dev/null || echo "No extended attributes found or getfattr not available"
        echo ""
        echo "LSATTR information:"
        lsattr /usr/bin/ping 2>/dev/null || echo "No lsattr information available"
    else
        echo "File /usr/bin/ping not found"
    fi

    echo ""
    echo "=== Disk Usage Summary ==="
    du -sh / 2>/dev/null | head -1
} > /manifest-tail.txt

# Creating the sidecars above bumped the root directory's mtime, and the
# host-side listing records it, so pin it here rather than only after removal.
test -z "$SOURCE_DATE_EPOCH" || touch -h -d "@$SOURCE_DATE_EPOCH" /
