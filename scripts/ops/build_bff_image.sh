#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TAG="${1:-depotru-bff:prod-$(date -u +%Y%m%d)}"

DIRTY="$(git -C "${ROOT}" status --porcelain --untracked-files=normal)"
if [[ -n "${DIRTY}" ]]; then
  echo "Refusing to build ${TAG}: working tree is not clean." >&2
  echo "Commit or remove these changes so the image matches the revision label:" >&2
  printf '%s\n' "${DIRTY}" >&2
  exit 1
fi

COMMIT="$(git -C "${ROOT}" rev-parse HEAD)"
REF="$(git -C "${ROOT}" rev-parse --abbrev-ref HEAD)"
[[ "${REF}" == "HEAD" ]] && REF="detached"

docker build \
  --provenance=false \
  -f "${ROOT}/deploy/bff/Containerfile" \
  --build-arg "GIT_COMMIT=${COMMIT}" \
  --build-arg "GIT_REF=${REF}" \
  -t "${TAG}" \
  "${ROOT}"

echo "${TAG} revision=$(docker image inspect "${TAG}" --format '{{index .Config.Labels "org.opencontainers.image.revision"}}')"
