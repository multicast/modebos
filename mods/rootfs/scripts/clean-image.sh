#!/bin/bash
# Reset machine identity and transient state before an artifact is packed or
# converted. It runs twice: in the rootfs flow before the tarball is packed,
# and in the disk flow after the target stage installed packages onto the
# unpacked filesystem. The disk image needs the same removals because those
# installs reintroduce package lists, logs and caches, and a freshly generated
# SSH host key would make two builds of one VERSION differ. Host keys are safe
# to drop: sshd-keygen.service recreates them at boot.
set -e

# Do not remove the files, just clear their contents
rm -f /etc/machine-id /etc/hostname /var/lib/dbus/machine-id
touch /etc/machine-id /etc/hostname
chown -R debian:debian /home/debian

py3clean /usr/ || true

rm -f \
  /var/log/alternatives.log \
  /var/log/bootstrap.log \
  /var/log/dpkg.log

rm -rf /var/cache/apt/archives/* \
  /var/lib/apt/lists/* \
  /var/log/apt/*

# Both are rebuilt on demand and are not stable between identical builds.
rm -f /var/cache/ldconfig/aux-cache
# SSH host keys are regenerated at boot by sshd-keygen.service; keeping the
# build-time keys would make every image (and its tarball) unique.
rm -f /etc/ssh/ssh_host_*

install -d -o root -g root -m 0755 /var/log
install -d -o root -g root -m 0755 /var/log/apt
