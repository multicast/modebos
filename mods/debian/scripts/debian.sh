#!/bin/bash
set -Eueo pipefail

echo "I: create user"
# The account has no password: images are reached with an SSH key, injected by
# cloud-init at first boot or into a disposable copy at test time. A locked
# account also keeps /etc/shadow identical between reproducible builds.
adduser --gecos debian --disabled-password debian
adduser debian sudo
