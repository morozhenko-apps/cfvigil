#!/usr/bin/env bash
# Canonical signed Fedora release image for disposable GitHub-hosted jobs.
set -Eeuo pipefail
umask 077

readonly archive='Fedora-Container-Base-Generic-45-1.4.x86_64.oci.tar.xz'
readonly checksum='Fedora-Container-45-1.4-x86_64-CHECKSUM'
readonly base='https://dl.fedoraproject.org/pub/fedora/linux/releases/45/Container/x86_64/images'
readonly fingerprint='4F50A6114CD5C6976A7F1179655A4B02F577861E'
readonly sha='cfd51bdc8a26bc6f23c6993145e19e9a2be4c7af2aefa1f309c5e05e5beac197'
readonly manifest='5dab15dabf50442527c7564bcc07f7cefdd45d709d5b358c6ad349fafe43e3a3'
readonly config='eb84cdfb60fba9acbe56091d4c7ac457924e34856122d47de46e1a9a9b710f36'
refuse() { printf 'Fedora release image refused: %s\n' "$1" >&2; exit 1; }

[[ $# == 2 && ${GITHUB_ACTIONS:-} == true && ${RUNNER_ENVIRONMENT:-} == github-hosted ]] || refuse 'GitHub-hosted job only'
[[ ${GITHUB_RUN_ID:-} =~ ^[0-9]{1,20}$ && ${GITHUB_RUN_ATTEMPT:-} =~ ^[0-9]{1,8}$ ]] || refuse 'missing run identity'
[[ "$2" =~ ^(rpm|copr|native)$ ]] || refuse 'unexpected acceptance scope'
tag="local/fedora-release-acceptance:$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$2"
image_id="sha256:$config"
cleanup_image() {
  local actual
  if actual=$(docker image inspect --format '{{.Id}}' "$tag" 2>/dev/null); then
    [[ "$actual" == "$image_id" ]] || { printf 'Unexpected Fedora image identity; not removing\n' >&2; return 1; }
    docker image rm "$tag" >&2 || return 1
    ! docker image inspect "$tag" >/dev/null 2>&1 || return 1
  fi
}
case "$1" in
  cleanup) cleanup_image; exit ;;
  prepare) ;;
  *) refuse 'unexpected operation' ;;
esac
command -v skopeo >/dev/null || refuse 'missing hosted Skopeo prerequisite'
docker info --format '{{.ServerVersion}}' >/dev/null || refuse 'Docker daemon unavailable'
[[ -n ${RUNNER_TEMP:-} && -d "$RUNNER_TEMP" && ! -L "$RUNNER_TEMP" ]] || refuse 'missing runner workspace'
! docker image inspect "$tag" >/dev/null 2>&1 || refuse 'temporary tag already exists'
! docker image inspect "$image_id" >/dev/null 2>&1 || refuse 'image already exists; preserve preexisting state'
work=$(mktemp -d "$RUNNER_TEMP/fedora-release-image.XXXXXXXX")
loaded=false
finish() {
  local status=$?
  trap - EXIT
  if [[ "$loaded" == true && "$status" != 0 ]]; then
    cleanup_image || status=1
  fi
  rm -rf -- "$work"
  [[ ! -e "$work" && ! -L "$work" ]] || status=1
  exit "$status"
}
trap finish EXIT
fetch() {
  curl -fSsL --proto '=https' --proto-redir '=https' --connect-timeout 15 --max-time 180 \
    --max-filesize "$3" --output "$work/$2" "$1"
}
fetch 'https://fedoraproject.org/fedora.gpg' fedora.gpg 2097152
fetch "$base/$checksum" "$checksum" 65536
fetch "$base/$archive" "$archive" 73217804
[[ $(stat -c %s "$work/$archive") == 73217804 ]] || refuse 'unexpected archive size'
mkdir -m 700 "$work/gnupg"
gpg --no-options --homedir "$work/gnupg" --batch --import "$work/fedora.gpg" >/dev/null 2>&1
gpg --no-options --homedir "$work/gnupg" --batch --export "$fingerprint" > "$work/release.gpg"
[[ -s "$work/release.gpg" ]] || refuse 'Fedora release key unavailable'
gpgv --homedir "$work/gnupg" --keyring "$work/release.gpg" --status-fd 1 \
  --output "$work/checksum.txt" "$work/$checksum" 2>/dev/null |
  awk -v f="$fingerprint" '$2=="VALIDSIG" {if ($3!=f && $NF!=f) exit 1; found++} END{if(found!=1) exit 1}' ||
  refuse 'Fedora release signature mismatch'
[[ $(grep -Fxc "SHA256 ($archive) = $sha" "$work/checksum.txt") == 1 ]] || refuse 'signed archive checksum mismatch'
printf '%s  %s\n' "$sha" "$work/$archive" | sha256sum --check --status || refuse 'archive bytes differ'
# Only the pinned and signed archive is decompressed. Read exact members, never
# extract paths to the filesystem or execute any downloaded programs.
xz -dc -- "$work/$archive" > "$work/image.tar"
tar -xOf "$work/image.tar" index.json | jq -e --arg manifest "sha256:$manifest" \
  '.schemaVersion==2 and (.manifests|length)==1 and .manifests[0].digest==$manifest and .manifests[0].annotations["org.opencontainers.image.ref.name"]=="fedora:45"' >/dev/null
tar -xOf "$work/image.tar" "blobs/sha256/$manifest" > "$work/manifest.json"
printf '%s  %s\n' "$manifest" "$work/manifest.json" | sha256sum --check --status
jq -e --arg config "$image_id" '.schemaVersion==2 and .config.digest==$config and (.layers|length)==1' "$work/manifest.json" >/dev/null
tar -xOf "$work/image.tar" "blobs/sha256/$config" > "$work/config.json"
printf '%s  %s\n' "$config" "$work/config.json" | sha256sum --check --status
jq -e '.os=="linux" and .architecture=="amd64" and .config.Labels["org.opencontainers.image.vendor"]=="Fedora Project" and .config.Labels["org.opencontainers.image.version"]=="45" and .config.Labels["org.opencontainers.image.title"]=="fedora"' "$work/config.json" >/dev/null
# Skopeo is included in the Ubuntu 24.04 hosted runner image. Its local
# transport converts the verified OCI archive, not a registry reference.
loaded=true
timeout 120s skopeo copy "oci-archive:$work/image.tar" "docker-daemon:$tag" >&2
[[ $(docker image inspect --format '{{.Id}}|{{.Os}}|{{.Architecture}}' "$tag") == "$image_id|linux|amd64" ]] || refuse 'imported image identity mismatch'
printf '%s\n' "$image_id"
