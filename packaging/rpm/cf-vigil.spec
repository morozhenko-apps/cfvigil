# Prebuilt candidate: keep the previously verified ELF bytes unchanged.
%global debug_package %{nil}
%global _build_id_links none
%global __strip /bin/true
Name: cf-vigil
Version: %{cfvigil_version}
Release: 1
Summary: Cloudflare deployment and incident monitoring
License: Apache-2.0
URL: https://morozhenko.com/en/cfvigil/
Source0: CFVigil-%{version}-linux-x64.tar.gz
ExclusiveArch: x86_64
# ELF dependency generation remains enabled, including versioned symbols.
Requires: libgtk-layer-shell.so.0()(64bit)
Requires: libayatana-appindicator3.so.1()(64bit)
Requires: libwebkit2gtk-4.1.so.0()(64bit)
Requires: libgtk-3.so.0()(64bit)

%description
Read-only desktop companion for Cloudflare Workers and Pages.

%prep
%setup -q -n CFVigil-%{version}-linux-x64

%build
# Application compilation already occurred in the validated Linux build.

%install
install -Dm755 usr/bin/cfvigil %{buildroot}/usr/bin/cfvigil
install -Dm644 usr/lib/CFVigil/gstreamer-1.0/libgsttauriasset.so %{buildroot}/usr/lib/CFVigil/gstreamer-1.0/libgsttauriasset.so
install -Dm644 usr/share/applications/CFVigil.desktop %{buildroot}/usr/share/applications/CFVigil.desktop
install -Dm644 usr/share/icons/hicolor/256x256/apps/cfvigil.png %{buildroot}/usr/share/icons/hicolor/256x256/apps/cfvigil.png
install -Dm644 LICENSE %{buildroot}/usr/share/licenses/cf-vigil/LICENSE
install -Dm644 NOTICE %{buildroot}/usr/share/licenses/cf-vigil/NOTICE

%files
%license /usr/share/licenses/cf-vigil/LICENSE
%license /usr/share/licenses/cf-vigil/NOTICE
/usr/bin/cfvigil
%dir /usr/lib/CFVigil
%dir /usr/lib/CFVigil/gstreamer-1.0
/usr/lib/CFVigil/gstreamer-1.0/libgsttauriasset.so
/usr/share/applications/CFVigil.desktop
/usr/share/icons/hicolor/256x256/apps/cfvigil.png
