#!/usr/bin/env bash
# Run on the stock builder and again after the GPU Docker runtime is configured.
# No pulls here. A missing image or a lost pin must fail the AMI build.
set -euo pipefail
manifest="${DOCKER_CACHE_CONFIG_ROOT:-/etc}/jenkins/docker-cache-images"
test -s "$manifest"
read -r -a expected <<< "${DOCKER_CACHE_IMAGES:?Set DOCKER_CACHE_IMAGES}"
if ! cmp -s "$manifest" <(printf '%s\n' "${expected[@]}"); then
    echo "Cached images differ from the expected catalog for this architecture" >&2
    exit 1
fi
case "$(uname -m)" in
    aarch64) arch=arm64 ;;
    x86_64) arch=amd64 ;;
    *) exit 1 ;;
esac
index=0
while IFS= read -r image; do
    [[ "$image" =~ ^[a-z0-9_./-]+@sha256:[a-f0-9]{64}$ ]]
    id=$(docker image inspect --format '{{.Id}}' "$image")
    platform=$(docker image inspect --format '{{.Os}}/{{.Architecture}}' "$image")
    pin=$(docker container inspect --format '{{.Image}} {{.State.Running}} {{index .Config.Labels "ci.ami-cache"}}' "ci-ami-cache-$index")
    [[ "$platform" == "linux/$arch" && -n "$id" && "$pin" == "$id false true" ]]
    printf 'Verified %s %s %s\n' "$platform" "$image" "$id"
    index=$((index+1))
done < "$manifest"
(( index > 0 ))
docker system df
sync
