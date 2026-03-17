# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

VERSION = $(shell grep '^version =' pyproject.toml | cut -d'"' -f2)
SOURCE_TAR = sp_ovirt-$(VERSION).tar.gz
GIT_FILES = $(shell git ls-files)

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
		--define "_topdir $(PWD)/build" \
		--define "_sourcedir $(PWD)/dist" \
		-ba sp-ovirt.spec
