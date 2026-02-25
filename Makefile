# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

SOURCES = \
	src/sp_ovirt/__init__.py \
	src/sp_ovirt/log_util.py \
	src/sp_ovirt/ovirt_adapter.py \
	src/sp_ovirt/sp_api.py \
	src/sp_ovirt/vdsm_adapter.py \
	src/sp_ovirt/vdsm_hook.py


EXTRA_DIST = \
	LICENSES/Apache-2.0.txt \
	Makefile \
	pyproject.toml \
	README.md \
	sp-ovirt.spec

VERSION = $(shell grep '^version =' pyproject.toml | cut -d'"' -f2)
SOURCE_TAR = sp_ovirt-$(VERSION).tar.gz

clean: clean-build clean-dist

clean-build:
	sudo rm -rf build

clean-dist:
	rm -rf dist

dist: clean-build $(SOURCES) $(EXTRA_DIST)
	mkdir -p build/sp-ovirt-$(VERSION)
	cp -r $(SOURCES) $(EXTRA_DIST) build/sp-ovirt-$(VERSION)/
	tar czf build/$(SOURCE_TAR) -C build sp-ovirt-$(VERSION)

dist-python: dist/$(SOURCE_TAR)

dist/$(SOURCE_TAR): $(SOURCES) $(EXTRA_DIST)
	python3 -m build

rpm: dist-python
	rpmbuild \
		--define "_topdir $(PWD)/build" \
		--define "_sourcedir $(PWD)/dist" \
		-ba sp-ovirt.spec
