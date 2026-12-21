#!/usr/bin/env bash
# Install the website price Magento sync timer on archlinux3.
# Runs in the arch3 user systemd manager with the depotru-website-sync image.
#
# Usage (from a repo checkout on archlinux3):
#   ./scripts/ops/install_website_price_timer.sh
#
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
UNIT_DIR="${HOME}/.config/systemd/user"
SYNC_ENV="/opt/stacks/depotru/env/website-stock.env"
SYNC_IMAGE="depotru-website-sync:20261219-iva"

if [[ ! -d /opt/stacks/depotru/magento || ! -f "${SYNC_ENV}" || ! -x /usr/bin/docker ]]; then
  echo "Website price sync runs on archlinux3 (moved 2026-12-19); refusing to install on $(hostname)." >&2
  echo "The old omarchy timers are disabled to prevent duplicate writers." >&2
  echo "Manage on archlinux3: ssh arch3@archlinux3 'systemctl --user status depotru-website-price.timer'" >&2
  exit 2
fi
if ! /usr/bin/docker image inspect "${SYNC_IMAGE}" >/dev/null 2>&1; then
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
systemctl --user enable --now depotru-website-price.timer

echo ""
echo "Installed depotru-website-price.timer"
systemctl --user list-timers depotru-website-price.timer --no-pager || true
echo ""
echo "Manual run:"
echo "  systemctl --user start depotru-website-price.service"
echo "  journalctl --user -u depotru-website-price.service -n 40 --no-pager"
echo "  tail -5 /opt/stacks/depotru/website-sync/reports/website_price_sync.log"
