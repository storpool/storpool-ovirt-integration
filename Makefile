# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

VERSION = $(shell grep '^version =' pyproject.toml | cut -d'"' -f2)
SOURCE_TAR = sp_ovirt-$(VERSION).tar.gz
GIT_FILES = $(shell git ls-files)
CONTAINER_ENGINE = docker
CONTAINER_IMAGE = sp-ovirt-el9

default: rpm

clean: clean-build clean-dist

clean-build:
	rm -rf build

clean-dist:
	rm -rf dist

dist-python: dist/$(SOURCE_TAR)

dist/$(SOURCE_TAR): $(GIT_FILES)
	python3 -m build

rpm: dist-python
	rpmbuild \
		--define "_topdir $(CURDIR)/build" \
		--define "_sourcedir $(CURDIR)/dist" \
		-ba sp-ovirt.spec

container:
	$(CONTAINER_ENGINE) build -t $(CONTAINER_IMAGE) .

rpm-container: container
	$(CONTAINER_ENGINE) run --rm \
		-u "$(shell id -u):$(shell id -g)" \
		-v "$(CURDIR):/src" \
		$(CONTAINER_IMAGE)
