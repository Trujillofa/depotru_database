# Website stock — J3 warehouse allowlist

**Issue:** [depositotrujillo.co#182](https://github.com/Trujillofa/depositotrujillo.co/issues/182)
**Storefront parity:** [depositotrujillo.co#395](https://github.com/Trujillofa/depositotrujillo.co/issues/395)
**Code SSOT:** `business_analyzer.core.website_warehouse_policy`
**CLI:** `depotru-website-stock`

## Problem

b2c.smart-business.app aggregates J3 inventory into Magento MSI (`default` + `CENTRO`).
If **all** J3 almacenes are included, website salable qty can include stock that must not be sold online (garantías, exhibición, ML, etc.).

Magento never stores J3 codes — filtering must happen **before** Magento (B2C config) or via a controlled writer that only posts allowlisted totals.

## Policy (ops 2026-07-14; CON added 2026-08-20)

Do not copy this table into other modules — import
`WEBSITE_WAREHOUSE_DENYLIST` / `website_warehouse_allowlist()` from
`business_analyzer.core.website_warehouse_policy`.

### Denylist (exclude)

| Code | Name |
|------|------|
| BDT | BODEGA AJUSTES TEMPORALES |
| CEN | 005 GARANTIAS |
| EXH | BOD EXHIBICION ALMACEN |
| EXD | BOD EXHIBICION DISTRIBUCIONES |
| MDL | MERCADO LIBRE |
| TRA | MCIA COMITECAFE |
| CON | CONTABILIDAD (accounting/service SKUs 0130010001–0130010006) |

### Allowlist (include)

ALM, SUR, BD6, BOD, DIS, FLO, B.ROT

### Magento dual source

Website channel uses stock **Total Disponible** = `default` + `CENTRO` **intentionally** (promos).
Do not collapse MSI stock linkage without a new product decision.

## CLI

```bash
# Impact: how much qty sits on denylisted warehouses
depotru-website-stock

# Top SKUs with excluded stock (JSON)
depotru-website-stock --json --top-n 50

# Compare a SKU to Magento MSI (needs MAGENTO_BASE_URL + MAGENTO_ACCESS_TOKEN)
depotru-website-stock --sku 0020280079 --compare-magento

# Gated write (optional; B2C may overwrite)
depotru-website-stock --sku 0020280079 --apply --source-code default
```

## Preferred ops path

1. Apply the same denylist in **b2c.smart-business.app** warehouse selection.
2. Use this repo’s CLI to **measure** impact and verify SKUs.
3. Until B2C is fixed, run the **scheduled MSI re-apply** (below).

## Scheduled Magento re-apply (until B2C denylist)

Counteracts b2c.smart-business re-push of denylist warehouses.

**Runtime (moved from omarchy to `archlinux3` on 2026-12-19; moved to
`archlinux2` on 2026-12-21):** system systemd timers on `archlinux2`
(`User=arch2`) run one-shot containers from `depotru-website-sync:20261219`
(the BFF `prod-20261218b` image under a pinned tag). Schedule is unchanged,
with `America/Bogota` explicit in the timer because `archlinux2` uses UTC:

- `07:15, 09:15, 11:15, 13:15, 15:15, 17:15, 21:30` America/Bogota.

The alert watcher (`depotru-sync-watch.timer`, every 30 minutes) also runs on
`archlinux2`. Two external dead-man watchers check the `archlinux2` watcher
heartbeat over restricted SSH and alert if `archlinux2` is unreachable or stops
heartbeating:

- `archlinux3` (`depotru-external-watch.timer`, `:10` and `:40` UTC) checks over
  the LAN IP.
- `trujillo-server` (Hetzner cron, `:20` and `:50` UTC) checks over Tailscale,
  so it remains independent of `archlinux3`.

Both use a key restricted to reading
`/opt/stacks/depotru/security/sync_watch_state.json`. The old `archlinux3` stock
watcher and the omarchy fallback timer are disabled.

```bash
# Status / logs / manual run
ssh root@archlinux2 'systemctl status depotru-website-stock-allowlist.timer --no-pager'
ssh root@archlinux2 'journalctl -u depotru-website-stock-allowlist.service -n 40 --no-pager'
ssh root@archlinux2 'tail -5 /opt/stacks/depotru/website-sync/reports/website_stock_allowlist_sync.log'
ssh root@archlinux2 'systemctl start depotru-website-stock-allowlist.service'
ssh root@archlinux2 'systemctl status depotru-sync-watch.timer --no-pager'
ssh root@archlinux3 'systemctl status depotru-external-watch.timer --no-pager'
ssh trujillo-server 'cat /etc/cron.d/depotru-sync-watch; tail -5 /home/emilio/depotru-watch/watch.log'

# Installer: root on archlinux2 only (refuses elsewhere to avoid duplicate timers)
./scripts/ops/install_website_stock_timer.sh

# Local dry-run/diagnosis (no Magento write)
PYTHONPATH=src .venv/bin/python scripts/ops/run_website_stock_allowlist_sync.py --dry-run
PYTHONPATH=src .venv/bin/python scripts/ops/run_website_stock_allowlist_sync.py
```

Credentials: `/opt/stacks/depotru/env/website-stock.env` (mode 600, on
`archlinux2`); `MAGENTO_ENV_PHP` points to `/opt/magento/config/env.php`
mounted read-only from `/opt/stacks/depotru/magento` (host
`/opt/stacks/depotru/magento/config/env.php`). Requires J3/SmartBusiness DB
access from the container env file. Stock timers/services on omarchy are
disabled, as is the old `archlinux3` stock watcher. The separate price-sync
changes are tracked in their own PR and that timer remains paused. Old logs
remain in `~/business_reports/` on omarchy for rollback.

## Related

- `docs/reference/j3system-sales-warehouse-query.md` — sales warehouse routing
- Sibling runbook: `depositotrujillo.co/docs/runbooks/b2c-website-warehouse-allowlist.md`
