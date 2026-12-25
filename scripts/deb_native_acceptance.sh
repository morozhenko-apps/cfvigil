#!/usr/bin/env bash
# Disposable Ubuntu package-manager test. Never install on the build host.
set -Eeuo pipefail

UBUNTU='docker.io/library/ubuntu@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a'

refuse() { printf 'DEB acceptance refused: %s\n' "$1" >&2; exit 1; }
valid_version() { [[ "$1" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] && [[ ${#1} -le 32 ]]; }
valid_sha() { [[ "$1" =~ ^[0-9a-f]{64}$ ]]; }
verify_bytes() { printf '%s  %s\n' "$1" "$2" | sha256sum --check --status; }

product_paths() {
  case "$1" in
    repoticker) binary=repoticker; appdir=repoticker; desktop=repoticker.desktop; app_id=com.morozhenko.repoticker ;;
    cf-vigil) binary=cfvigil; appdir=CFVigil; desktop=CFVigil.desktop; app_id=com.morozhenko.cfvigil ;;
    *) refuse 'unsupported package identity' ;;
  esac
  plugin="/usr/lib/$appdir/gstreamer-1.0/libgsttauriasset.so"
  files=("/usr/bin/$binary" "$plugin" "/usr/share/applications/$desktop"
    "/usr/share/icons/hicolor/256x256/apps/$binary.png")
}

identity() {
  local file=$1 package=$2 version=$3
  [[ -f "$file" && ! -L "$file" ]] || refuse 'package missing'
  [[ $(dpkg-deb -f "$file" Package) == "$package" &&
     $(dpkg-deb -f "$file" Version) == "$version" &&
     $(dpkg-deb -f "$file" Architecture) == amd64 ]] || refuse 'wrong DEB identity'
}

inside() {
  [[ $# == 3 || $# == 5 ]] || refuse 'expected package, version, hash and optional prior identity'
  [[ ${DEB_ACCEPTANCE_CONTAINER:-} == 1 && -f /.dockerenv && $(id -u) == 0 ]] || refuse 'container only'
  local package=$1 version=$2 sha=$3 candidate=/candidate.deb prior=/prior.deb
  product_paths "$package"
  valid_version "$version" && valid_sha "$sha" || refuse 'invalid version or hash'
  . /etc/os-release
  [[ "$ID" == ubuntu && "${VERSION_ID:-}" == 24.04 && $(dpkg --print-architecture) == amd64 ]] || refuse 'unexpected container distribution'
  identity "$candidate" "$package" "$version"
  verify_bytes "$sha" "$candidate" || refuse 'candidate hash mismatch'
  local prior_version="" prior_sha=""
  if [[ $# == 5 ]]; then
    prior_version=$4 prior_sha=$5
    valid_version "$prior_version" && valid_sha "$prior_sha" || refuse 'invalid prior identity'
    dpkg --compare-versions "$prior_version" lt "$version" || refuse 'prior version must be older'
    identity "$prior" "$package" "$prior_version"
    verify_bytes "$prior_sha" "$prior" || refuse 'prior hash mismatch'
  fi
  if dpkg-query -W -f='${db:Status-Abbrev}' "$package" 2>/dev/null | grep -q '^ii'; then refuse 'package already installed'; fi
  local f
  for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'preexisting product file'; done
  local scratch data_hash
  scratch=$(mktemp -d /tmp/deb-acceptance.XXXXXX)
  mkdir -p "$scratch/expected" "$scratch/home/.config/$app_id"
  local sentinel="$scratch/home/.config/$app_id/sentinel"
  printf '%s\n' 'synthetic user-data sentinel' > "$sentinel"
  data_hash=$(sha256sum "$sentinel" | cut -d ' ' -f1)
  dpkg-deb -x "$candidate" "$scratch/expected"
  local metadata="/usr/share/metainfo/$app_id.metainfo.xml"
  if [[ -f "$scratch/expected$metadata" && ! -L "$scratch/expected$metadata" ]]; then
    [[ ! -e "$metadata" && ! -L "$metadata" ]] || refuse 'preexisting metadata file'
    files+=("$metadata")
  fi
  export DEBIAN_FRONTEND=noninteractive
  apt-get update
  install_file() { apt-get -y --no-install-recommends install "$1"; }
  verify_installed() {
    [[ $(dpkg-query -W -f='${Version}|${Architecture}|${db:Status-Abbrev}' "$package") == "$version|amd64|ii " ]] || refuse 'wrong installed DEB identity'
    local verification
    verification=$(dpkg --verify "$package") || refuse 'installed package verification failed'
    [[ -z "$verification" ]] || refuse 'installed package verification differs'
    for f in "${files[@]}"; do
      [[ -f "$f" && ! -L "$f" ]] || refuse 'missing installed product file'
      cmp -- "$scratch/expected$f" "$f" || refuse 'installed bytes differ from candidate'
    done
    [[ -x "/usr/bin/$binary" ]] || refuse 'binary is not executable'
    local output
    for f in "/usr/bin/$binary" "$plugin"; do
      output=$(ldd -r "$f" 2>&1) || { printf '%s\n' "$output" >&2; refuse 'loader check failed'; }
      if grep -Eiq 'not found|undefined symbol' <<< "$output"; then
        printf '%s\n' "$output" >&2; refuse 'runtime libraries or symbols missing'
      fi
    done
    verify_bytes "$data_hash" "$sentinel" || refuse 'synthetic data changed'
  }
  remove_candidate() {
    apt-get -y purge "$package"
    if dpkg-query -W -f='${db:Status-Abbrev}' "$package" 2>/dev/null | grep -q '^ii'; then refuse 'package still installed'; fi
    for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'product file left after removal'; done
    verify_bytes "$data_hash" "$sentinel" || refuse 'synthetic data lost'
  }
  install_file "$candidate"
  verify_installed
  apt-get -y --no-install-recommends install --reinstall "$candidate"
  verify_installed
  remove_candidate
  printf 'PASS Ubuntu: native clean install, loader verification, same-version reinstall and purge\n'
  if [[ -n "$prior_version" ]]; then
    install_file "$prior"
    [[ $(dpkg-query -W -f='${Version}|${Architecture}|${db:Status-Abbrev}' "$package") == "$prior_version|amd64|ii " ]] || refuse 'wrong installed prior version'
    mkdir "$scratch/prior"
    dpkg-deb -x "$prior" "$scratch/prior"
    cmp -- "$scratch/prior/usr/bin/$binary" "/usr/bin/$binary" || refuse 'prior binary mismatch'
    verify_bytes "$data_hash" "$sentinel" || refuse 'synthetic data changed by prior install'
    install_file "$candidate"
    verify_installed
    remove_candidate
    printf 'PASS Ubuntu: genuine upgrade %s -> %s and purge; synthetic data preserved\n' "$prior_version" "$version"
  else
    printf 'No previous-version upgrade claim: explicit verified prior package not supplied\n'
  fi
  local audit
  audit=$(dpkg --audit) || refuse 'package database audit failed'
  [[ -z "$audit" ]] || refuse 'package database audit failed'
}

if [[ ${1:-} == --inside ]]; then
  shift; inside "$@"; exit
fi

[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted && ${GITHUB_REF:-} == refs/heads/dev ]] || refuse 'GitHub-hosted dev candidate job only'
[[ $# == 3 || $# == 6 ]] || refuse 'expected package, version, candidate directory and optional prior file, version, hash'
package=$1 version=$2 directory=$3
product_paths "$package"
valid_version "$version" || refuse 'invalid package version'
[[ -d "$directory" && ! -L "$directory" ]] || refuse 'missing candidate directory'
[[ -n ${RUNNER_TEMP:-} && -d "$RUNNER_TEMP" ]] || refuse 'missing candidate workspace'
root=$(realpath "$RUNNER_TEMP")
directory=$(realpath "$directory")
[[ "$directory" == "$root/"* ]] || refuse 'candidate must be in runner-owned temporary directory'
name="${binary}_${version}_amd64.deb"
file="$directory/$name" side="$directory/$name.sha256"
[[ -f "$file" && ! -L "$file" && -f "$side" && ! -L "$side" && $(stat -c %s "$side") -le 256 ]] || refuse 'missing DEB or checksum'
sha=$(cut -d ' ' -f1 "$side")
valid_sha "$sha" || refuse 'invalid candidate checksum'
[[ $(cat "$side") == "$sha  $name" ]] || refuse 'unexpected checksum identity'
verify_bytes "$sha" "$file" || refuse 'candidate hash mismatch'
identity "$file" "$package" "$version"
mounts=()
prior_args=()
if [[ $# == 6 ]]; then
  prior_file=$4 prior_version=$5 prior_sha=$6
  valid_version "$prior_version" && valid_sha "$prior_sha" || refuse 'invalid prior identity'
  dpkg --compare-versions "$prior_version" lt "$version" || refuse 'prior version must be older'
  [[ -f "$prior_file" && ! -L "$prior_file" ]] || refuse 'missing prior DEB'
  prior_file=$(realpath "$prior_file")
  [[ "$prior_file" == "$root/"* && $(basename "$prior_file") == "${binary}_${prior_version}_amd64.deb" ]] || refuse 'prior must be in runner-owned temporary directory'
  verify_bytes "$prior_sha" "$prior_file" || refuse 'prior hash mismatch'
  identity "$prior_file" "$package" "$prior_version"
  mounts+=(--mount "type=bind,source=$prior_file,target=/prior.deb,readonly")
  prior_args+=("$prior_version" "$prior_sha")
fi
script=$(realpath "$0")
[[ ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]] || refuse 'missing run identity'
owner="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
container="deb-acceptance-$package-$owner"
# Only exact, hash-verified input files and the script enter the disposable container.
if ! timeout --signal=TERM --kill-after=30s 20m docker run --rm --platform linux/amd64 --name "$container" \
    --security-opt=no-new-privileges --label "org.deb-acceptance.owner=$owner" \
    --mount "type=bind,source=$file,target=/candidate.deb,readonly" \
    --mount "type=bind,source=$script,target=/acceptance.sh,readonly" "${mounts[@]}" \
    --env DEB_ACCEPTANCE_CONTAINER=1 --entrypoint /bin/bash "$UBUNTU" \
    /acceptance.sh --inside "$package" "$version" "$sha" "${prior_args[@]}"; then
  if docker container inspect "$container" >/dev/null 2>&1; then
    [[ $(docker container inspect --format '{{ index .Config.Labels "org.deb-acceptance.owner" }}' "$container") == "$owner" ]] || refuse 'unexpected container ownership'
    docker container rm -f "$container" >/dev/null || refuse 'container cleanup failed'
  fi
  refuse 'native transaction did not pass'
fi
