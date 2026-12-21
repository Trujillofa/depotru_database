# Stable Platform BFF

Keeps `/v1` (assistant tools) running across reboots and exposes it publicly for Magento.

## Container image

Build `depotru-bff` with the Git commit embedded as `org.opencontainers.image.revision`:

```bash
./scripts/ops/build_bff_image.sh depotru-bff:prod-YYYYMMDD
docker image inspect depotru-bff:prod-YYYYMMDD \
  --format '{{index .Config.Labels "org.opencontainers.image.revision"}}'
```

The script passes `GIT_COMMIT` and `GIT_REF` to `deploy/bff/Containerfile` and refuses to build from a working tree with uncommitted or untracked changes, so the revision label always matches the build inputs. Commit or remove pending changes before building; do not build production images without those labels.

## Architecture

```
systemd --user depotru-bff.service
    → uvicorn api:app :8000
systemd --user depotru-bff-tunnel.service
    → cloudflared
         named  → fixed hostname (CLOUDFLARE_TUNNEL_TOKEN)
         quick  → *.trycloudflare.com + optional Magento base_url sync
Magento ChatClient → https://…/v1/assistant/chat
```

## Install (this machine)

```bash
cd ~/Projects/depotru_database
./scripts/ops/install_stable_bff.sh
```

Requires:

- `.venv` with project deps
- `deploy/bff/env.bff` (created from example)
- Magento SSH key if `BFF_SYNC_MAGENTO=1` (quick mode)

## Named tunnel (stable hostname — preferred)

Requires Cloudflare login for the account that owns DNS (e.g. `depositotrujillo.co`).
Until you have access, use **quick tunnel** mode (default) — systemd keeps it up and
auto-syncs Magento `base_url` when the hostname changes.

### When you have Cloudflare access

**Dashboard token (easiest):**

1. Zero Trust → Networks → Tunnels → Create → Cloudflared connector → copy **token**
2. Public Hostname: `bff.depositotrujillo.co` → `http://127.0.0.1:8000`
3. Put in `deploy/bff/env.bff`:

```bash
BFF_TUNNEL_MODE=named
CLOUDFLARE_TUNNEL_TOKEN=eyJ...
```

4. Run:

```bash
./scripts/ops/setup_named_tunnel.sh bff.depositotrujillo.co
# or: systemctl --user restart depotru-bff-tunnel
```

5. Magento once: `config:set dt_assistant/general/base_url 'https://bff.depositotrujillo.co'`

**CLI alternative:** `cloudflared tunnel login` then
`./scripts/ops/setup_named_tunnel.sh bff.depositotrujillo.co`

## Quick tunnel (auto Magento sync)

Default after install. On each tunnel start, URL is written to
`deploy/bff/last_tunnel_url.txt` and Magento `dt_assistant/general/base_url` is updated over SSH.

**Credentials** (same stack as website stock allowlist sync):

1. `MAGENTO_SSH_PASSWORD` in `env.bff` / `.env`, or
2. `MAGENTO_ENV_PHP` → sibling `depositotrujillo.co/config/env.php` (`server.password`)

Key auth is optional. A broken/missing key passphrase no longer blocks sync if
password is available via env.php.

```bash
systemctl --user restart depotru-bff depotru-bff-tunnel
cat deploy/bff/last_tunnel_url.txt
journalctl --user -u depotru-bff-tunnel -n 30 --no-pager
# Manual sync test:
# set -a; source deploy/bff/env.bff; set +a
# PYTHONPATH=src .venv/bin/python -c "from scripts... "  # or restart tunnel unit
```

## Cross-sell affinity table (`advisor_cross_sell_affinity`)

The tool `catalog.cross_sell_affinity` reads the precomputed affinity table first;
if the table is empty or unreachable for that SKU, it falls back to the live J3
query. The job only **reads** `SmartBusiness.dbo.banco_datos`; it writes the
advisor table only when `--apply` is passed.

```bash
cd ~/Projects/depotru_database
set -a; . deploy/bff/env.bff; set +a   # provides ADVISOR_DATABASE_URL

# Dry-run: measures and prints; writes nothing.
PYTHONPATH=src .venv/bin/python -m business_analyzer.jobs.cross_sell_affinity

# Apply: replaces the table in one transaction.
PYTHONPATH=src .venv/bin/python -m business_analyzer.jobs.cross_sell_affinity --apply
```

Demo/test target (SQLite, no Neon):

```bash
PYTHONPATH=src .venv/bin/python -m business_analyzer.jobs.cross_sell_affinity \
  --target-sqlite /tmp/advisor_affinity.sqlite --apply
```

Opt-in cron example (after the 02:00 J3 mart refresh; adjust the path/user):

```cron
30 2 * * * cd /home/yderf/Projects/depotru_database && set -a && . deploy/bff/env.bff && set +a && PYTHONPATH=src .venv/bin/python -m business_analyzer.jobs.cross_sell_affinity --apply >> ~/business_reports/cross_sell_affinity.log 2>&1
```

`ADVISOR_AFFINITY_SQLITE` takes precedence over `ADVISOR_DATABASE_URL` and is
meant only for demo/tests. `DATABASE_URL` is accepted as a fallback if
`ADVISOR_DATABASE_URL` is not set.

## Ops

```bash
systemctl --user status depotru-bff depotru-bff-tunnel
journalctl --user -u depotru-bff -f
curl -s http://127.0.0.1:8000/v1/health
```

Stop:

```bash
systemctl --user disable --now depotru-bff-tunnel depotru-bff
```

## Security

- Do not commit `deploy/bff/env.bff` or tunnel tokens.
- Use `PLATFORM_API_KEYS=…:public` for Magento only.
- Named tunnel + HTTPS hostname is production-grade; quick tunnel is for ops/dev continuity.

## Magento reachability note (2026-11-06)

Shared Magento hosting (`174.142.205.80`) **cannot** reach Tailscale Funnel
(`*.ts.net`) — TCP times out. Funnel is fine for ops/browsers on the open
internet, but **`dt_assistant/general/base_url` must stay on a hostname the
Magento host can dial**: Cloudflare quick/named tunnel, or another public edge.

Attempted `https://omarchy.tail65d80f.ts.net:8444` → Magento curl timeout →
reverted to the active trycloudflare URL.
