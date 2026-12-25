#!/usr/bin/env bash
# Disposable Arch package transactions only; no host install or AUR upload.
set -Eeuo pipefail
refuse() { printf 'AUR native acceptance refused: %s\n' "$1" >&2; exit 1; }
verify_bytes() { printf '%s  %s\n' "$1" "$2" | sha256sum --check --status; }
[[ ${AUR_ACCEPTANCE_CONTAINER:-} == 1 && -f /.dockerenv && $(id -u) == 0 ]] || refuse 'container only'
[[ $# == 5 ]] || refuse 'expected product, version, archive name, two hashes'
product=$1 version=$2 name=$3 sha=$4 recipe_sha=$5
[[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ && ${#version} -le 32 ]] || refuse 'invalid version'
[[ "$sha" =~ ^[0-9a-f]{64}$ && "$recipe_sha" =~ ^[0-9a-f]{64}$ ]] || refuse 'invalid hash'
. /etc/os-release
[[ "$ID" == arch && $(uname -m) == x86_64 ]] || refuse 'unexpected container distribution'
deps=(gtk3 gtk-layer-shell libayatana-appindicator webkit2gtk-4.1 gstreamer gst-plugins-base)
case "$product" in
  RepoTicker) binary=repoticker; appdir=repoticker; desktop=repoticker.desktop; deps+=(git) ;;
  CFVigil) binary=cfvigil; appdir=CFVigil; desktop=CFVigil.desktop ;;
  *) refuse 'unsupported product' ;;
esac
package="$binary-bin"
[[ "$name" == "$product-$version-linux-x64.tar.gz" ]] || refuse 'wrong canonical source name'
verify_bytes "$sha" /candidate.tar.gz || refuse 'candidate hash mismatch'
verify_bytes "$recipe_sha" /PKGBUILD || refuse 'recipe hash mismatch'
# No keyring bypass and no partial Arch upgrade. The image and package mirror
# path are independent of the product's unpublished immutable source URL.
pacman -Syu --noconfirm --needed base-devel "${deps[@]}"
useradd --create-home --shell /bin/bash aur-builder
mkdir /build /expected
install -m644 /PKGBUILD /build/PKGBUILD
install -m644 /candidate.tar.gz "/build/$name"
cp /etc/makepkg.conf /build/makepkg.conf
# makepkg must use the exact cached source: refuse download on cache miss.
printf '\nDLAGENTS=("https::/usr/bin/false")\nPKGEXT=".pkg.tar.zst"\n' >> /build/makepkg.conf
chown -R aur-builder:aur-builder /build
cd /build
as_builder() { runuser -u aur-builder -- env -i HOME=/home/aur-builder PATH=/usr/bin LC_ALL=C SRCDEST=/build makepkg --config /build/makepkg.conf "$@"; }
as_builder --printsrcinfo > /expected/.SRCINFO
grep -Fx "pkgbase = $package" /expected/.SRCINFO
grep -Fx "pkgname = $package" /expected/.SRCINFO
grep -Eq "^[[:space:]]+pkgver = ${version//./\\.}$" /expected/.SRCINFO
grep -Eq '^[[:space:]]+arch = x86_64$' /expected/.SRCINFO
grep -Eq "^[[:space:]]+sha256sums = $sha$" /expected/.SRCINFO
as_builder --verifysource --noconfirm
as_builder --noconfirm
out="/build/$package-$version-1-x86_64.pkg.tar.zst"
[[ -f "$out" && ! -L "$out" ]] || refuse 'package missing'
[[ $(pacman -Qp "$out") == "$package $version-1" ]] || refuse 'wrong package identity'
verify_bytes "$sha" "/build/$name" || refuse 'source archive changed'
tar -xzf /candidate.tar.gz -C /expected
root="/expected/$product-$version-linux-x64"
plugin="/usr/lib/$appdir/gstreamer-1.0/libgsttauriasset.so"
files=("/usr/bin/$binary" "$plugin" "/usr/share/applications/$desktop" "/usr/share/icons/hicolor/256x256/apps/$binary.png" "/usr/share/licenses/$package/LICENSE" "/usr/share/licenses/$package/NOTICE")
originals=("usr/bin/$binary" "${plugin#/}" "usr/share/applications/$desktop" "usr/share/icons/hicolor/256x256/apps/$binary.png" LICENSE NOTICE)
metadata="usr/share/metainfo/com.morozhenko.$binary.metainfo.xml"
if [[ -f "$root/$metadata" && ! -L "$root/$metadata" ]]; then
  files+=("/$metadata")
  originals+=("$metadata")
fi
if pacman -Q "$package" >/dev/null 2>&1; then refuse 'package already installed'; fi
for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'preexisting product file'; done
mkdir -p /home/aur-builder/.config
sentinel=/home/aur-builder/.config/synthetic-sentinel
printf '%s\n' 'synthetic data' > "$sentinel"
data_hash=$(sha256sum "$sentinel" | cut -d ' ' -f1)
verify_installed() {
  [[ $(pacman -Q "$package") == "$package $version-1" ]] || refuse 'wrong installed identity'
  pacman -Qk "$package"
  local i f mode output
  for i in "${!files[@]}"; do
    f=${files[$i]}; [[ -f "$f" && ! -L "$f" ]] || refuse 'missing installed product file'
    cmp -- "$root/${originals[$i]}" "$f" || refuse 'installed bytes differ'
    mode=644; [[ $i == 0 ]] && mode=755
    [[ $(stat -c %a "$f") == "$mode" ]] || refuse 'installed mode differs'
  done
  for f in "/usr/bin/$binary" "$plugin"; do
    output=$(ldd -r "$f" 2>&1) || { printf '%s\n' "$output" >&2; refuse 'loader check failed'; }
    if grep -Eiq 'not found|undefined symbol' <<< "$output"; then printf '%s\n' "$output" >&2; refuse 'runtime libraries or symbols missing'; fi
  done
  verify_bytes "$data_hash" "$sentinel" || refuse 'synthetic data changed'
  # Package ownership is the exact admitted regular file paths; directories are
  # permitted, but no additional file or symlink may enter the native package.
  local entry count=0
  while IFS= read -r entry; do
    if [[ -d "$entry" && ! -L "$entry" ]]; then continue; fi
    [[ -f "$entry" && ! -L "$entry" ]] || refuse 'unexpected native package member'
    printf '%s\n' "${files[@]}" | grep -Fxq "$entry" || refuse 'unexpected native file'
    count=$((count+1))
  done < <(pacman -Qlq "$package")
  [[ $count == "${#files[@]}" ]] || refuse 'incomplete native inventory'
}
pacman -U --noconfirm "$out"
verify_installed
pacman -U --noconfirm "$out"
verify_installed
pacman -R --noconfirm "$package"
if pacman -Q "$package" >/dev/null 2>&1; then refuse 'package still installed'; fi
for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'product file left after removal'; done
verify_bytes "$data_hash" "$sentinel" || refuse 'synthetic data lost'
# First channel candidate: no prior AUR package or live URL claim.
printf 'PASS Arch: genuine makepkg/SRCINFO, pacman clean install, loader verification, reinstall and removal; no AUR submission or live source claim\n'
