# Security

## Credentials

Database, Magento, API, and other secrets belong in a local `.env` file (or the
host secret store). Never commit them.

- Copy `.env.example` to `.env` and fill in values locally.
- `.env` is gitignored. Do not add allowlist exceptions for secret files.
- Docs and scripts must use placeholders such as `<DB_SERVER>`, `<DB_USER>`,
  and `<DB_PASSWORD>`, or load values with `os.getenv(...)`.

More detail: [docs/SECURITY.md](docs/SECURITY.md).

## Secret scanning

Gitleaks runs via pre-commit (see `.pre-commit-config.yaml` and `.gitleaks.toml`)
to block new credential literals on the working tree.

```bash
pre-commit install
pre-commit run gitleaks --all-files
```

## History

This repository's git history may still contain old secrets that were committed
before the HEAD cleanup. Removing them from the current tree does **not** rotate
them or purge history.

`.gitleaks.toml` scans the working tree and staged diffs only; history is out of
scope by design. To scan history before deciding:

```bash
gitleaks detect --source . --log-opts="--all" --redact --no-banner
```

The repository owner should:

1. Rotate SQL Server, Magento, and any other credentials that were ever committed.
2. Rewrite history with `git filter-repo` (or equivalent) if those historical
   copies must be purged.

This cleanup does not rotate passwords and does not rewrite history.

## Rotation and history purge — runbook

**Order matters: rotate first, purge second.** Purging history does not
invalidate a credential that leaked; only rotation does. Clones and forks that
already exist keep the old copy regardless of what the origin does.

### 1. Rotate on the server (owner, sysadmin)

```sql
-- BI / reporting login
ALTER LOGIN [<bi_login>] WITH PASSWORD = N'<new-secret>' , CHECK_POLICY = ON;
-- Assistant / storefront login (separate account, see Least privilege)
ALTER LOGIN [<assistant_login>] WITH PASSWORD = N'<new-secret>' , CHECK_POLICY = ON;
```

Treat the previous value as burned even if it never appeared public.

### 2. Update every consumer

- `./.env` (`DB_PASSWORD`, and `.env` of sibling checkouts)
- systemd `EnvironmentFile=` targets: `/etc/systemd/system/*.service`,
  `~/.config/depotru-bff.env`
- CI/CD secret stores, dashboard/tool configs, anything under `deploy/`

Then restart the consumers and prove one query still works before moving on.

### 3. Purge history (only after rotation)

```bash
git clone --mirror <repo-url> repo-mirror.git
cd repo-mirror.git
# Replace every occurrence of each string, keep the files but redact values:
printf '%s==>REDACTED\n' '<old-secret>' > ../replacements.txt
git filter-repo --replace-text ../replacements.txt --force
git push --force --all && git push --force --tags
```

Alternatively `--invert-paths --path <file>` to drop whole files (for example
archived docs that carried plaintext credentials). Then:

- tell every collaborator to re-clone (old clones still hold the secret);
- delete and re-create forks, or ask their owners to do so;
- assume GitHub-side objects (PR refs, cached tarballs) may persist.

If the purge cannot be done carefully, **making the repository private is the
safer fallback** — but it does not undo the exposure that already happened.

### 4. Revoke, do not just delete

Any API key, token, or password that was ever committed must be revoked at its
provider (Grok/xAI, DeepSeek, GitHub, Magento, SQL Server). Deleting the line
from a file or from history changes nothing for a value someone already copied.

## Least privilege

The account the application uses must not be a server administrator.

- BI/reporting login: `SELECT` on the specific schemas it reads (typically
  `dbo` in `banco_datos`/`banco_cartera`/`productos_adicional` and the J3
  tables it queries). Membership in `db_datareader` at most; **never**
  `sysadmin`, `db_owner`, or `securityadmin`.
- Storefront assistant login: a separate, narrower account.
- Human/admin work keeps its own account; do not share it with the app.

Verify what an account actually is:

```sql
SELECT SUSER_NAME() AS login, IS_SRVROLEMEMBER('sysadmin') AS is_sysadmin,
       IS_SRVROLEMEMBER('db_owner') AS is_db_owner;
SELECT r.name FROM sys.server_role_members m
  JOIN sys.server_principals p ON p.principal_id = m.member_principal_id
  JOIN sys.server_principals r ON r.principal_id = m.role_principal_id
 WHERE p.name = '<bi_login>';
```

## Transport

Do not send database credentials or query results over an unencrypted TDS
session across the public internet. Either:

- require encryption (`DB_ENCRYPT=yes`, with a server certificate the client
  can validate), or
- reach the server over a private path (VPN/Tailscale) instead of publishing
  the SQL port.

A public SQL port should be restricted to known source addresses; server logs
and `sys.dm_exec_sessions` show who is actually connected.

## Reporting issues

Do not open a public issue that includes secrets. Contact the maintainer
privately (see README).
