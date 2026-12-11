<!-- SPDX-FileCopyrightText: 2025 Matej Kovac <matej.kovac+modebos@gmail.com> -->
<!-- SPDX-License-Identifier: GPL-3.0-or-later -->

# debian

Creates the default `debian` user (`adduser --gecos debian --disabled-password`, member of `sudo`) and deploys its home overlay (`/home/debian/.ssh/`). Runs in-rootfs immediately after [minbase](../minbase/README.md), before any mod that drops files into the home directory, so `adduser` sees a clean home.

The account is password-locked on purpose: an image is reached with an SSH key, never a shipped password. A `cloud` image receives one from a cloud-init NoCloud seed at first boot; `test-image` generates a key per run and either seeds it or injects it into a disposable copy with `virt-customize`.

For a developer build, drop your own public key in `files/home/debian/.ssh/authorized_keys`. The path is git-ignored, so it never ships in a repository build; it is a developer key, not a credential of the distribution.
