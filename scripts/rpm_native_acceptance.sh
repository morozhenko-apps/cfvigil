#!/usr/bin/env bash
# Disposable native package-manager test. Never install on the build host.
set -Eeuo pipefail

TUMBLEWEED='registry.opensuse.org/opensuse/tumbleweed@sha256:9cef4b7221f2858a39e1196ed1569870205c29822bd8fc75b7ef41128b399fb4'

refuse() { printf 'RPM acceptance refused: %s\n' "$1" >&2; exit 1; }

product_paths() {
  case "$1" in
    repoticker) binary=repoticker; appdir=repoticker; desktop=repoticker.desktop ;;
    cf-vigil) binary=cfvigil; appdir=CFVigil; desktop=CFVigil.desktop ;;
    *) refuse 'unsupported package identity' ;;
  esac
  plugin="/usr/lib/$appdir/gstreamer-1.0/libgsttauriasset.so"
  files=("/usr/bin/$binary" "$plugin" "/usr/share/applications/$desktop"
    "/usr/share/icons/hicolor/256x256/apps/$binary.png"
    "/usr/share/licenses/$1/LICENSE" "/usr/share/licenses/$1/NOTICE")
}

valid_version() { [[ "$1" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] && [[ ${#1} -le 32 ]]; }
valid_sha() { [[ "$1" =~ ^[0-9a-f]{64}$ ]]; }
verify_bytes() { printf '%s  %s\n' "$1" "$2" | sha256sum --check --status; }

inside() {
  [[ $# == 4 ]] || refuse 'expected distro, package, version and hash'
  [[ ${RPM_ACCEPTANCE_CONTAINER:-} == 1 && -f /.dockerenv && $(id -u) == 0 ]] || refuse 'container only'
  local distro=$1 package=$2 version=$3 sha=$4 file=/candidate.rpm
  product_paths "$package"
  valid_version "$version" && valid_sha "$sha" || refuse 'invalid version or hash'
  [[ -f "$file" && ! -L "$file" ]] || refuse 'candidate missing'
  verify_bytes "$sha" "$file" || refuse 'candidate hash mismatch'
  # Distribution identity is checked before invoking a package manager.
  . /etc/os-release
  case "$distro:$ID" in
    fedora:fedora) [[ ${VERSION_ID:-} == 45 ]] || refuse 'unexpected Fedora major version' ;;
    tumbleweed:opensuse-tumbleweed) ;;
    *) refuse 'unexpected container distribution' ;;
  esac
  printf 'Native transaction: %s %s\n' "$ID" "${VERSION_ID:-rolling}"
  local expected="$package|$version|1|x86_64" fmt='%{NAME}|%{VERSION}|%{RELEASE}|%{ARCH}'
  [[ $(rpm -qp --qf "$fmt" "$file") == "$expected" ]] || refuse 'wrong RPM identity'
  local metadata="/usr/share/metainfo/com.morozhenko.$binary.metainfo.xml"
  local inventory
  inventory=$(rpm -qpl "$file") || refuse 'candidate inventory unavailable'
  if grep -Fxq "$metadata" <<< "$inventory"; then files+=("$metadata"); fi
  if rpm -q "$package" >/dev/null 2>&1; then refuse 'package already installed'; fi
  local f
  for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'preexisting product file'; done
  local data_dir
  data_dir=$(mktemp -d /tmp/rpm-acceptance-data.XXXXXX)
  printf '%s\n' 'synthetic user-data sentinel' > "$data_dir/sentinel"
  local data_hash
  data_hash=$(sha256sum "$data_dir/sentinel" | cut -d ' ' -f1)

  install_candidate() {
    case "$distro" in
      fedora) dnf -y --setopt=localpkg_gpgcheck=0 --setopt=install_weak_deps=False install "$file" ;;
      tumbleweed) zypper --non-interactive install --no-recommends --allow-unsigned-rpm "$file" ;;
    esac
  }
  reinstall_candidate() {
    case "$distro" in
      fedora) dnf -y --setopt=localpkg_gpgcheck=0 reinstall "$file" ;;
      tumbleweed) zypper --non-interactive install --force --no-recommends --allow-unsigned-rpm "$file" ;;
    esac
  }
  verify_installed() {
    [[ $(rpm -q --qf "$fmt" "$package") == "$expected" ]] || refuse 'wrong installed RPM identity'
    rpm -V "$package"
    for f in "${files[@]}"; do [[ -f "$f" && ! -L "$f" ]] || refuse 'missing installed product file'; done
    [[ -x "/usr/bin/$binary" ]] || refuse 'binary is not executable'
    local output
    for f in "/usr/bin/$binary" "$plugin"; do
      output=$(ldd -r "$f" 2>&1) || { printf '%s\n' "$output" >&2; refuse 'loader check failed'; }
      if grep -Eiq 'not found|undefined symbol' <<< "$output"; then
        printf '%s\n' "$output" >&2; refuse 'runtime libraries or symbols missing'
      fi
    done
    verify_bytes "$data_hash" "$data_dir/sentinel" || refuse 'synthetic data changed'
  }
  install_candidate
  verify_installed
  reinstall_candidate
  verify_installed
  case "$distro" in
    fedora) dnf -y remove "$package" ;;
    tumbleweed) zypper --non-interactive remove "$package" ;;
  esac
  if rpm -q "$package" >/dev/null 2>&1; then refuse 'package still installed'; fi
  for f in "${files[@]}"; do [[ ! -e "$f" && ! -L "$f" ]] || refuse 'product file left after removal'; done
  verify_bytes "$data_hash" "$data_dir/sentinel" || refuse 'synthetic data lost'
  rm -f -- "$data_dir/sentinel"
  rmdir -- "$data_dir"
  printf 'PASS %s: native install, loader verification, reinstall and removal (not a GUI or previous-version upgrade test)\n' "$distro"
}

if [[ ${1:-} == --inside ]]; then
  shift
  inside "$@"
  exit
fi

[[ ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || refuse 'GitHub-hosted dev candidate or exact tagged release job only'
[[ ${GITHUB_REF:-} == refs/heads/dev || ( ${GITHUB_EVENT_NAME:-} == push && ${GITHUB_REF:-} == "refs/tags/v${2:-}" &&
      ${GITHUB_WORKFLOW_REF:-} == "morozhenko-apps/cfvigil/.github/workflows/protected-release.yml@${GITHUB_REF:-}" ) ]] ||
  refuse 'GitHub-hosted dev candidate or exact tagged release job only'
[[ $# == 3 ]] || refuse 'expected package, version and candidate directory'
package=$1 version=$2 directory=$3
product_paths "$package"
valid_version "$version" || refuse 'invalid package version'
[[ -d "$directory" && ! -L "$directory" ]] || refuse 'missing candidate directory'
[[ -n ${RUNNER_TEMP:-} && -d "$RUNNER_TEMP" ]] || refuse 'missing candidate workspace'
root=$(realpath "$RUNNER_TEMP")
directory=$(realpath "$directory")
[[ "$directory" == "$root/"* ]] || refuse 'candidate must be in runner-owned temporary directory'
name="$package-$version-1.x86_64.rpm"
file="$directory/$name"
side="$file.sha256"
[[ -f "$file" && ! -L "$file" && -f "$side" && ! -L "$side" && $(stat -c %s "$side") -le 256 ]] || refuse 'missing RPM or checksum'
sha=$(cut -d ' ' -f1 "$side")
valid_sha "$sha" || refuse 'invalid candidate checksum'
[[ $(cat "$side") == "$sha  $name" ]] || refuse 'unexpected checksum identity'
verify_bytes "$sha" "$file" || refuse 'candidate hash mismatch'
script=$(realpath "$0")
[[ ${GITHUB_RUN_ID:-} =~ ^[0-9]+$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]+$ ]] || refuse 'missing run identity'
status=0
fedora_helper="$(dirname "$script")/fedora_release_image.sh"
fedora_prepared=false
cleanup_fedora() {
  if [[ "$fedora_prepared" == true ]]; then
    bash "$fedora_helper" cleanup rpm
    fedora_prepared=false
  fi
}
trap cleanup_fedora EXIT
for distro in fedora tumbleweed; do
  pull_args=()
  case "$distro" in
    fedora)
      if ! image=$(bash "$fedora_helper" prepare rpm); then
        printf 'FAIL fedora: signed release image admission did not pass\n' >&2
        status=1
        continue
      fi
      fedora_prepared=true
      pull_args=(--pull=never)
      ;;
    tumbleweed) image=$TUMBLEWEED ;;
  esac
  printf '\nChecking %s on %s\n' "$package" "$image"
  owner="$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
  container="rpm-acceptance-$package-$distro-$owner"
  # No host directories, socket or credentials are mounted; only two files.
  if ! timeout --signal=TERM --kill-after=30s 20m docker run --rm --platform linux/amd64 "${pull_args[@]}" --name "$container" \
      --security-opt=no-new-privileges --label "org.rpm-acceptance.owner=$owner" \
      --mount "type=bind,source=$file,target=/candidate.rpm,readonly" \
      --mount "type=bind,source=$script,target=/acceptance.sh,readonly" \
      --env RPM_ACCEPTANCE_CONTAINER=1 --entrypoint /bin/bash "$image" \
      /acceptance.sh --inside "$distro" "$package" "$version" "$sha"; then
    printf 'FAIL %s: native transaction did not pass\n' "$distro" >&2
    status=1
    # The unique hosted-run container may outlive a terminated Docker CLI.
    if docker container inspect "$container" >/dev/null 2>&1; then
      [[ $(docker container inspect --format '{{ index .Config.Labels "org.rpm-acceptance.owner" }}' "$container") == "$owner" ]] || refuse 'unexpected container ownership'
      docker container rm -f "$container" >/dev/null || refuse 'container cleanup failed'
    fi
  fi
  if [[ "$distro" == fedora ]]; then cleanup_fedora; fi
done
trap - EXIT
exit "$status"
