#!/usr/bin/env bash
# Read-only native COPR repository acceptance, in a disposable Fedora 45 container.
set -Eeuo pipefail
FEDORA='quay.io/fedora/fedora@sha256:4de6843a213aa8533d273f1de00ab7e71bec7d33c6481b810d63fc07efd3ca83'
refuse() { printf 'COPR acceptance refused: %s\n' "$1" >&2; exit 1; }
valid_identity() {
  [[ "$1" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ && ${#1} -le 32 &&
     "$2" =~ ^[0-9a-f]{64}$ && "$3" =~ ^[0-9A-F]{40}$ ]]
}
fetch_exact() {
  local url=$1 output=$2 maximum=$3 status
  [[ ! -e "$output" && ! -L "$output" ]] || refuse 'download target already exists'
  status=$(curl -fsS --proto '=https' --max-time 120 --max-filesize "$maximum" \
    --output "$output" --write-out '%{http_code}' "$url") || refuse 'public download failed'
  [[ "$status" == 200 && -s "$output" ]] || refuse 'public download was not HTTP 200'
}
check_cached_rpm() {
  local cache=$1 name=$2 sha=$3
  local -a rpms
  mapfile -d '' -t rpms < <(find "$cache" -type f -name "$name.rpm" -print0)
  [[ ${#rpms[@]} == 1 ]] || refuse 'exact repository RPM not retained by DNF'
  printf '%s  %s\n' "$sha" "${rpms[0]}" | sha256sum --check --status ||
    refuse 'installed repository RPM differs from verified public bytes'
}
inside() {
  [[ $# == 3 && -f /.dockerenv && $(id -u) == 0 ]] || refuse 'container only'
  local version=$1 sha=$2 fpr=$3
  valid_identity "$version" "$sha" "$fpr" || refuse 'bad identity'
  source /etc/os-release
  [[ "$ID" == fedora && "$VERSION_ID" == 45 && "$(uname -m)" == x86_64 ]] || refuse 'unexpected Fedora ABI'
  dnf -y --setopt=install_weak_deps=False install curl gnupg2 findutils
  local base='https://download.copr.fedorainfracloud.org/results/morozhenko/cfvigil'
  local release='1.copr.fc45' repo='cfvigil-copr-verified'
  local package='cf-vigil' name="cf-vigil-$version-$release.x86_64"
  # The source uploaded from Ubuntu is 1.copr; RPM reparses the spec in
  # Fedora and derives the binary source NVR from the rendered release.
  local source_name="cf-vigil-$version-$release.src.rpm"
  local url="$base/fedora-45-x86_64/Packages/c/$name.rpm"
  local work cleanup_command repo_file="/etc/yum.repos.d/$repo.repo"
  [[ ! -e "$repo_file" && ! -L "$repo_file" ]] || refuse 'repository config already exists'
  work=$(mktemp -d /tmp/copr-acceptance.XXXXXX)
  chmod 700 "$work"
  printf -v cleanup_command 'rm -rf -- %q; rm -f -- %q' "$work" "$repo_file"
  trap "$cleanup_command" EXIT
  mkdir -m 700 "$work/gnupg" "$work/rpmdb" "$work/cache" "$work/data"
  fetch_exact "$base/pubkey.gpg" "$work/pubkey.gpg" 1048576
  local actual
  actual=$(GNUPGHOME="$work/gnupg" gpg --batch --show-keys --with-colons "$work/pubkey.gpg" | awk -F: '$1=="fpr"{print $10}')
  [[ "$actual" == "$fpr" ]] || refuse 'unexpected signing key fingerprint'
  rpmkeys --import "$work/pubkey.gpg"
  fetch_exact "$url" "$work/package.rpm" 367001600
  printf '%s  %s\n' "$sha" "$work/package.rpm" | sha256sum --check --status || refuse 'published package digest mismatch'
  local expected="$package|0|$version|$release|x86_64|$source_name"
  local fmt='%{NAME}|%{EPOCHNUM}|%{VERSION}|%{RELEASE}|%{ARCH}|%{SOURCERPM}'
  [[ $(rpm -qp --qf "$fmt" "$work/package.rpm") == "$expected" ]] || refuse 'unexpected RPM NEVRA or source'
  rpmkeys --dbpath "$work/rpmdb" --import "$work/pubkey.gpg"
  local signature
  signature=$(rpmkeys --dbpath "$work/rpmdb" --checksig --verbose "$work/package.rpm")
  grep -Ei 'signature.*OK' <<< "$signature" || refuse 'COPR package signature not verified'
  cat > "$repo_file" <<REPO
[$repo]
name=CFVigil verified COPR
baseurl=$base/fedora-45-x86_64/
enabled=1
gpgcheck=1
gpgkey=file://$work/pubkey.gpg
skip_if_unavailable=False
REPO
  local location
  location=$(dnf -q repoquery --repo="$repo" --location "$name")
  [[ "$location" == "$url" ]] || refuse 'unexpected repository package location'
  ! rpm -q "$package" >/dev/null 2>&1 || refuse 'package preinstalled'
  # Preserve the exact product files and loader checks of the native RPM gate.
  local binary='/usr/bin/cfvigil' plugin='/usr/lib/CFVigil/gstreamer-1.0/libgsttauriasset.so'
  local -a files=("$binary" "$plugin" "/usr/share/applications/CFVigil.desktop"
    "/usr/share/icons/hicolor/256x256/apps/cfvigil.png"
    "/usr/share/licenses/$package/LICENSE" "/usr/share/licenses/$package/NOTICE"
    "/usr/share/metainfo/com.morozhenko.cfvigil.metainfo.xml")
  local inventory f
  inventory=$(rpm -qpl "$work/package.rpm")
  for f in "${files[@]}"; do
    grep -Fxq "$f" <<< "$inventory" || refuse 'missing expected package payload'
    [[ ! -e "$f" && ! -L "$f" ]] || refuse 'preexisting product file'
  done
  printf '%s\n' 'synthetic user-data sentinel' > "$work/data/sentinel"
  local data_hash
  data_hash=$(sha256sum "$work/data/sentinel")
  # Root uses DNF5 system_cachedir, not the user cachedir. Retain the
  # transaction bytes and compare them to the separately observed signed RPM.
  local -a flags=(--setopt=tsflags= --setopt=install_weak_deps=False --setopt=keepcache=True --setopt="system_cachedir=$work/cache")
  verify_installed() {
    check_cached_rpm "$work/cache" "$name" "$sha"
    [[ $(rpm -q --qf "$fmt" "$package") == "$expected" ]] || refuse 'wrong installed RPM identity'
    rpm -V "$package"
    for f in "${files[@]}"; do [[ -f "$f" && ! -L "$f" ]] || refuse 'missing installed product file'; done
    [[ -x "$binary" ]] || refuse 'binary is not executable'
    local output
    for f in "$binary" "$plugin"; do
      output=$(ldd -r "$f" 2>&1) || refuse 'loader check failed'
      ! grep -Eiq 'not found|undefined symbol' <<< "$output" || refuse 'runtime libraries missing'
    done
    [[ "$(sha256sum "$work/data/sentinel")" == "$data_hash" ]] || refuse 'synthetic data changed'
  }
  dnf -y "${flags[@]}" install --from-repo="$repo" "$name"
  verify_installed
  dnf -y "${flags[@]}" reinstall --from-repo="$repo" "$name"
  verify_installed
  dnf -y --setopt=clean_requirements_on_remove=False remove "$package"
  ! rpm -q "$package" >/dev/null 2>&1 || refuse 'removal failed'
  for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'product file left after removal'; done
  [[ "$(sha256sum "$work/data/sentinel")" == "$data_hash" ]] || refuse 'synthetic data lost'
  rm -rf -- "$work"
  rm -f -- "$repo_file"
  [[ ! -e "$work" && ! -L "$work" && ! -e "$repo_file" && ! -L "$repo_file" ]] || refuse 'temporary files remain'
  trap - EXIT
  printf 'PASS signed COPR RPM, exact DNF repository install, loader verification, reinstall and removal; no GUI or device acceptance\n'
}
if [[ ${1:-} == --inside ]]; then shift; inside "$@"; exit; fi
[[ $# == 3 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || refuse 'GitHub-hosted verification only'
[[ ${GITHUB_WORKFLOW_REF:-} == morozhenko-apps/cfvigil/.github/workflows/copr-release.yml@refs/heads/main ||
   ${GITHUB_WORKFLOW_REF:-} == morozhenko-apps/cfvigil/.github/workflows/copr-release.yml@refs/heads/dev ]] || refuse 'unexpected workflow'
valid_identity "$1" "$2" "$3" || refuse 'bad identity'
[[ ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]] || refuse 'missing run identity'
owner="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"; name="copr-acceptance-$owner"
script=$(realpath "$0")
if ! timeout --signal=TERM --kill-after=30s 25m docker run --rm --platform linux/amd64 --name "$name" \
    --security-opt=no-new-privileges --label "org.copr-acceptance.owner=$owner" \
    --mount "type=bind,source=$script,target=/acceptance.sh,readonly" \
    --entrypoint /bin/bash "$FEDORA" /acceptance.sh --inside "$@"; then
  if docker container inspect "$name" >/dev/null 2>&1; then
    [[ $(docker container inspect --format '{{ index .Config.Labels "org.copr-acceptance.owner" }}' "$name") == "$owner" ]] || refuse 'unexpected container ownership'
    docker container rm -f "$name" >/dev/null
  fi
  refuse 'native transaction failed'
fi
