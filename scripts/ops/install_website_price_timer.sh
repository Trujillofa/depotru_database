#!/usr/bin/env bash
# Install the website price Magento sync timer on archlinux3.
# Runs in the arch3 user systemd manager with the depotru-website-sync image.
# Installs unit files paused/disabled by default; pass --enable to activate.
#
# Usage (from a repo checkout on archlinux3):
#   ./scripts/ops/install_website_price_timer.sh [--enable]
#
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
UNIT_DIR="${HOME}/.config/systemd/user"
MAGENTO_DIR="${DEPOTRU_MAGENTO_DIR:-/opt/stacks/depotru/magento}"
SYNC_ENV="${DEPOTRU_PRICE_SYNC_ENV:-/opt/stacks/depotru/env/website-stock.env}"
DOCKER_BIN="${DEPOTRU_DOCKER_BIN:-/usr/bin/docker}"
SYNC_IMAGE="depotru-website-sync:20261219-iva"

ENABLE_TIMER=0
for arg in "$@"; do
  case "${arg}" in
    --enable)
      ENABLE_TIMER=1
      ;;
    -h|--help)
      echo "Usage: $0 [--enable]"
      echo "  Install depotru-website-price.{service,timer} on archlinux3 (paused by default)."
      echo "  Pass --enable to enable and start depotru-website-price.timer."
      exit 0
      ;;
    *)
      echo "Unknown argument: ${arg}" >&2
      echo "Usage: $0 [--enable]" >&2
      exit 2
      ;;
  esac
done

HOST_NAME="$(uname -n)"
USER_NAME="$(id -un)"
if [[ "${HOST_NAME}" != "archlinux3" || "${USER_NAME}" != "arch3" || "$(id -u)" -eq 0 ]]; then
  echo "Website price sync runs on archlinux3 as user arch3; refusing to install on ${USER_NAME}@${HOST_NAME}." >&2
  echo "The old omarchy timers are disabled to prevent duplicate writers." >&2
  echo "Manage on archlinux3: ssh arch3@archlinux3 'systemctl --user status depotru-website-price.timer'" >&2
  exit 2
fi
if [[ ! -d "${MAGENTO_DIR}" || ! -f "${SYNC_ENV}" || ! -x "${DOCKER_BIN}" ]]; then
  echo "Missing ${MAGENTO_DIR}, ${SYNC_ENV}, or ${DOCKER_BIN} on ${HOST_NAME}." >&2
  exit 2
fi
if ! "${DOCKER_BIN}" image inspect "${SYNC_IMAGE}" >/dev/null 2>&1; then
  echo "Missing container image ${SYNC_IMAGE} (expected from depotru-bff:prod-20261218b)." >&2
  exit 2
fi

for tpl in depotru-website-price.service depotru-website-price.timer; do
  if [[ ! -f "${REPO}/deploy/systemd/${tpl}" ]]; then
    echo "Missing ${REPO}/deploy/systemd/${tpl}" >&2
    exit 2
  fi
done

mkdir -p "${UNIT_DIR}"
install -m 644 "${REPO}/deploy/systemd/depotru-website-price.service" \
  "${UNIT_DIR}/depotru-website-price.service"
install -m 644 "${REPO}/deploy/systemd/depotru-website-price.timer" \
  "${UNIT_DIR}/depotru-website-price.timer"

systemctl --user daemon-reload
if [[ "${ENABLE_TIMER}" -eq 1 ]]; then
  systemctl --user enable --now depotru-website-price.timer
  echo ""
  echo "Installed and enabled depotru-website-price.timer"
  systemctl --user list-timers depotru-website-price.timer --no-pager || true
else
  systemctl --user disable --now depotru-website-price.timer
  if systemctl --user is-enabled depotru-website-price.timer >/dev/null 2>&1; then
    echo "Failed to pause price synchronization: depotru-website-price.timer is still enabled." >&2
    exit 1
  fi
  if systemctl --user is-active depotru-website-price.timer >/dev/null 2>&1; then
    echo "Failed to pause price synchronization: depotru-website-price.timer is still active." >&2
    exit 1
  fi
  echo ""
  echo "Installed depotru-website-price.{service,timer} in paused state (not enabled)."
  echo "To activate scheduled Magento price writes explicitly:"
  echo "  ./scripts/ops/install_website_price_timer.sh --enable"
  echo "  # or: systemctl --user enable --now depotru-website-price.timer"
fi
echo ""
echo "Manual run:"
echo "  systemctl --user start depotru-website-price.service"
echo "  journalctl --user -u depotru-website-price.service -n 40 --no-pager"
echo "  tail -5 /opt/stacks/depotru/website-sync/reports/website_price_sync.log"
