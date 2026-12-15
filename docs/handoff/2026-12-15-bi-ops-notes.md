# BI ops notes (2026-12-15) — Vanna bind + Tailscale recovery

**No secrets.** Live keys stay in `/home/yderf/.config/depotru-inbox/env` and project `.env`.

## BI-02 — Vanna loopback-only

| Item | Value |
|---|---|
| Process | `business-analyzer.service` → `vanna_grok.py` |
| Desired bind | `127.0.0.1:8084` |
| Tailscale | `https://omarchy.tail65d80f.ts.net:8085/` → `http://127.0.0.1:8084` |
| Do not touch | Local `127.0.0.1:8085` = `image-embed-server.py` (unrelated) |
| Code default | `Config.HOST` default is now `127.0.0.1` (was `0.0.0.0`) |
| Unit | `deploy/systemd/business-analyzer.service` sets `HOST=127.0.0.1` `PORT=8084` |

### Apply / verify

```bash
# After deploying unit + code:
sudo cp deploy/systemd/business-analyzer.service /etc/systemd/system/business-analyzer.service
sudo systemctl daemon-reload
sudo systemctl restart business-analyzer.service
ss -ltnp | grep 8084   # expect 127.0.0.1:8084 only
ss -ltnp | grep 8085   # expect 127.0.0.1:8085 image-embed + TS listen on tailscale0
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8084/
```

### Admin ACL

Authorized access is **Tailscale tailnet-only** on `:8085` (see `tailscale serve status`). The standalone Vanna UI is not on the LAN bind after BI-02. Inbox admin still deep-links via `VANNA_UI_URL`. Do not put a second password gate in front of TS unless operators agree — it would break bookmark/`VANNA_UI_URL` flows for admins already on the tailnet.

## BI-04 — dedicated BI API key (ops)

BFF `PLATFORM_API_KEYS` should include a **bi** audience entry separate from the sales/catalog key, e.g.:

```bash
# illustrative shape only — do not commit real keys
PLATFORM_API_KEYS=catalogkey:sales,bikey:bi,adminkey:admin,...
```

Inbox server env (not git):

```bash
DEPOTRU_BFF_BI_API_KEY=...   # maps to audience bi
DEPOTRU_BFF_BI_AUDIENCE=bi
# Keep DEPOTRU_BFF_API_KEY for catalog/advisor (sales)
```

**Migration order:** ship Inbox `callBffBi` / `callBffBiTool` on the BI key first.
`Audience.SALES` still includes `BI_INTERNAL` transitionally so the current prod
desk keeps working. After Inbox prod runs the BI key, remove `BI_INTERNAL` from
`Audience.SALES` (catalog≠BI end state).

## BI-06 — Tailscale serve recovery

Verified mapping (2026-12-15). Restore after reboot/reimage **without** colliding with unrelated serves:

```bash
# Inbox HTTPS (keep Woodpecker off :443 so /login is not hijacked)
tailscale serve --bg --https=443 http://127.0.0.1:3010
tailscale serve --bg --https=8444 http://127.0.0.1:3010

# Vanna (TS :8085 → loopback Vanna :8084). Never target local :8085.
tailscale serve --bg --https=8085 http://127.0.0.1:8084

# Woodpecker
tailscale serve --bg --https=9445 http://127.0.0.1:8100

tailscale serve status
```

Preserve any extra mappings (`:8790`, `:9443`, `:9444`, `:10000`, …) already present; only recreate the three BI/inbox-critical ones above if missing.

## Rollback

- Vanna bind: set `HOST=0.0.0.0` in the unit/env and restart (not preferred).
- BI ask exclusion failures: disable Inbox NL ask; keep independently verified `/v1/bi/reports/*`.
