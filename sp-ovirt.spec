# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

%global _description %{expand:
StorPool storage integration package and scripts for use in oVirt and Vdsm
}

Name:		sp-ovirt
Version:	%(grep '^version = "' pyproject.toml | cut -d '"' -f 2)
Release:	0%{?dist}
Summary:	StorPool oVirt Integration

License:	Apache-2.0
URL:		https://www.storpool.com/
Source0:	sp_ovirt-%{version}.tar.gz

BuildArch: noarch
Requires: python3 >= 3.6
BuildRequires: python3-devel
#BuildRequires: python3-tomli

%description %_description

%package -n python3-sp-ovirt
Summary:    StorPool oVirt Integration

%description -n python3-sp-ovirt %_description

%prep
%autosetup -n sp_ovirt-%{version}

%generate_buildrequires
%pyproject_buildrequires

%build
%pyproject_wheel

%install
%pyproject_install

%pyproject_save_files sp_ovirt

%files -n python3-sp-ovirt -f %{pyproject_files}
%doc README.md
%{_bindir}/sp-ovirt-adapter
%{_bindir}/sp-vdsm-adapter
%{_bindir}/sp-vdsm-hook

%changelog
* Tue Feb 24 2026 Viktor Ivanov <support@storpool.com> - 0.2.2-0
- PI-5083: Process Vdsm hook data by reference instead of copying
- PI-5069: Add logging filter for sensitive data

* Thu Feb 5 2026 Viktor Ivanov <support@storpool.com> - 0.2.1-0
- PI-4998: 4.5.8 attach protocol

* Mon Jan 19 2026 Viktor Ivanov <support@storpool.com> - 0.2.0-0
- PI-4671: Drop storpool.conf requirement on oVirt Engine appliance

* Tue Oct 28 2025 Viktor Ivanov <support@storpool.com> - 0.1.0-0
- Initial package release
