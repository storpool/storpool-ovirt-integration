# SPDX-FileCopyrightText: 2025 StorPool <support@storpool.com>
# SPDX-License-Identifier: Apache-2.0

%global _description %{expand:
StorPool storage integration package and scripts for use in oVirt and Vdsm
}

%{!?pkg_release: %global pkg_release 1}

%{!?qemu_user: %global qemu_user qemu}
%{!?vdsm_user: %global vdsm_user vdsm}
%{!?ovirtimg_user: %global ovirtimg_user ovirtimg}

Name:		sp-ovirt
Version:	%(grep '^version = "' pyproject.toml | cut -d '"' -f 2)
Release:	%{pkg_release}%{?dist}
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

install -d "%{buildroot}/etc/multipath/conf.d"
install -m 644 "%{_builddir}/sp_ovirt-%{version}/package/multipath/storpool_blacklist.conf" "%{buildroot}/etc/multipath/conf.d/storpool_blacklist.conf"

%post -n python3-sp-ovirt

if getent passwd "%{vdsm_user}" >/dev/null 2>&1; then
    usermod -aG disk "%{vdsm_user}"
fi

if getent passwd "%{qemu_user}" >/dev/null 2>&1; then
    usermod -aG disk "%{qemu_user}"
fi

if getent passwd "%{ovirtimg_user}" >/dev/null 2>&1; then
    usermod -aG disk "%{ovirtimg_user}"
fi

if systemctl is-active --quiet multipathd.service; then
    systemctl restart multipathd.service
fi

if [ -d /etc/ovirt-engine ] && [ -d /usr/share/ovirt-engine/managedblock ]; then
    ln -sfn %{_bindir}/sp-ovirt-adapter /usr/share/ovirt-engine/managedblock/storpool-adapter
fi

if [ -d /etc/vdsm ] && [ -d /usr/libexec/vdsm ]; then
    ln -sfn %{_bindir}/sp-vdsm-adapter /usr/libexec/vdsm/managedvolume-helper-storpool
    for hook in before_vm_start before_disk_hotplug; do
	if [ -d "/usr/libexec/vdsm/hooks/$hook" ]; then
	    ln -sfn %{_bindir}/sp-vdsm-hook "/usr/libexec/vdsm/hooks/$hook/99_storpool_hook"
	fi
    done
fi

%postun -n python3-sp-ovirt

if systemctl is-active --quiet multipathd.service; then
    systemctl restart multipathd.service
fi

%files -n python3-sp-ovirt -f %{pyproject_files}
%doc README.md
%{_bindir}/sp-ovirt-adapter
%{_bindir}/sp-vdsm-adapter
%{_bindir}/sp-vdsm-hook
/etc/multipath/conf.d/storpool_blacklist.conf

%changelog
* Wed Aug 05 2026 Viktor Ivanov <support@storpool.com> - 0.4.3
- PI-5908: Force discard=unmap on StorPool-backed disks

* Tue Aug 04 2026 Viktor Ivanov <support@storpool.com> - 0.4.2
- PI-5904: Resolve the main volume from the snapshot when creating a volume
  from a snapshot

* Tue Aug 04 2026 Viktor Ivanov <support@storpool.com> - 0.4.1
- PI-5051: Report storage domain capacity

* Fri May 22 2026 Viktor Ivanov <support@storpool.com> - 0.3.0
- PI-5493: Switch to managedblock symlink paths

* Tue Feb 24 2026 Viktor Ivanov <support@storpool.com> - 0.2.2
- PI-5083: Process Vdsm hook data by reference instead of copying
- PI-5069: Add logging filter for sensitive data
- PI-5107: Install multipathd blacklist, add various users to disk group

* Thu Feb 5 2026 Viktor Ivanov <support@storpool.com> - 0.2.1
- PI-4998: 4.5.8 attach protocol

* Mon Jan 19 2026 Viktor Ivanov <support@storpool.com> - 0.2.0
- PI-4671: Drop storpool.conf requirement on oVirt Engine appliance

* Tue Oct 28 2025 Viktor Ivanov <support@storpool.com> - 0.1.0
- Initial package release
