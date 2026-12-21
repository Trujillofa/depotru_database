#!/usr/bin/env bash
# Install the website stock allowlist Magento sync timer on archlinux2.
# Runs as a system systemd timer (User=arch2) with the depotru-website-sync image.
#
# Usage (as root on archlinux2, from a repo checkout):
#   ./scripts/ops/install_website_stock_timer.sh
#
set -euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
UNIT_DIR="/etc/systemd/system"
SYNC_ENV="/opt/stacks/depotru/env/website-stock.env"
SYNC_IMAGE="depotru-website-sync:20261219"

HOST_NAME="$(uname -n)"
if [[ "${HOST_NAME}" != "archlinux2" || "$(id -u)" -ne 0 ]]; then
  echo "Website stock allowlist sync runs on archlinux2 as a system timer; run as root on archlinux2 (host=${HOST_NAME})." >&2
  echo "The archlinux3 and omarchy timers are disabled to prevent duplicate writers." >&2
  echo "Manage on archlinux2: ssh root@archlinux2 'systemctl status depotru-website-stock-allowlist.timer --no-pager'" >&2
  exit 2
fi
if [[ ! -d /opt/stacks/depotru/magento || ! -f "${SYNC_ENV}" || ! -x /usr/bin/docker ]]; then
  echo "Missing /opt/stacks/depotru/magento, ${SYNC_ENV}, or /usr/bin/docker on ${HOST_NAME}." >&2
  exit 2
fi
if ! /usr/bin/docker image inspect "${SYNC_IMAGE}" >/dev/null 2>&1; then
  echo "Missing container image ${SYNC_IMAGE} (expected from depotru-bff:prod-20261218b)." >&2
  exit 2
fi

for tpl in depotru-website-stock-allowlist.service depotru-website-stock-allowlist.timer; do
  if [[ ! -f "${REPO}/deploy/systemd/${tpl}" ]]; then
    echo "Missing ${REPO}/deploy/systemd/${tpl}" >&2
    exit 2
  fi
done

mkdir -p "${UNIT_DIR}"
install -m 644 "${REPO}/deploy/systemd/depotru-website-stock-allowlist.service" \
  "${UNIT_DIR}/depotru-website-stock-allowlist.service"
install -m 644 "${REPO}/deploy/systemd/depotru-website-stock-allowlist.timer" \
  "${UNIT_DIR}/depotru-website-stock-allowlist.timer"

systemctl daemon-reload
systemctl enable --now depotru-website-stock-allowlist.timer

echo ""
echo "Installed depotru-website-stock-allowlist.timer"
systemctl list-timers depotru-website-stock-allowlist.timer --no-pager || true
echo ""
echo "Manual run:"
echo "  systemctl start depotru-website-stock-allowlist.service"
echo "  journalctl -u depotru-website-stock-allowlist.service -n 40 --no-pager"
echo "  tail -5 /opt/stacks/depotru/website-sync/reports/website_stock_allowlist_sync.log"
echo ""
echo "Dry-run on the repo host (no Magento write):"
echo "  cd ${REPO} && PYTHONPATH=src .venv/bin/python scripts/ops/run_website_stock_allowlist_sync.py --dry-run"
