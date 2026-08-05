# SPDX-FileCopyrightText: 2026 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

# An EL9 environment for building the RPM, or for anything else that needs a real
# EL userspace, on a host that is not EL itself.
#
# almalinux:9 is a multi-arch manifest, so this resolves to the architecture of
# whoever builds it as long as nothing passes --platform or sets
# DOCKER_DEFAULT_PLATFORM: aarch64 on an Apple Silicon Mac, x86_64 on an x86_64
# Linux box. No emulation either way. The package itself is BuildArch: noarch,
# so the RPM that comes out is the same one regardless.
#
#     make rpm-container
#
# or, by hand:
#
#     docker build -t sp-ovirt-el9 .
#     docker run --rm -u "$(id -u):$(id -g)" -v "$PWD:/src" sp-ovirt-el9
#
# The RPM lands in build/RPMS/noarch/ in the work tree.

FROM almalinux:9

# pyproject-rpm-macros and python3-wheel live in crb, python3-build and
# python3-hatchling in epel. The rest is base/appstream.
RUN dnf -y install dnf-plugins-core epel-release \
    && dnf config-manager --set-enabled crb \
    && dnf -y install \
        git-core \
        make \
        pyproject-rpm-macros \
        python3-build \
        python3-devel \
        python3-hatchling \
        python3-pip \
        python3-wheel \
        rpm-build \
    && dnf clean all

# The Makefile shells out to `git ls-files`, and git refuses to read a work tree
# owned by a different user than the one running it.
RUN git config --system --add safe.directory /src

# Do not litter the bind-mounted work tree with __pycache__ directories.
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /src
CMD ["make", "rpm"]
