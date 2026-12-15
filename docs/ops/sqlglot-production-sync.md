# sqlglot production dependency sync

`business_analyzer.ai.bi_api` uses **sqlglot** for T-SQL AST parse/rewrite of
canonical `banco_datos` document exclusions (`apply_canonical_document_exclusion`,
`verify_canonical_document_exclusions`). Without sqlglot importable in the
runtime interpreter, BI ask repair fails closed or cannot start.

## Declared / locked versions

| Source | Constraint / version |
|---|---|
| `pyproject.toml` | `sqlglot>=25.0.0` (covers `parse_one`, `exp.In`/`Not`/`Literal`/`TableAlias`, `.copy()`, `.set()`, `expressions`) |
| `uv.lock` | resolved **sqlglot 30.40.0** (as of this note) |

Do not lower the floor below 25 without re-checking those APIs.

## Interpreters

| Env | Path | Role |
|---|---|---|
| Development | `.venv` | local tests / Vanna UI / BFF |
| Production | `.venv-production` | systemd units (`deploy/systemd/business-analyzer*.service`) |

This doc describes how to **verify and sync**. It does **not** install into
`.venv-production` for you — operators run the install step intentionally.

## Preflight import check

Run both interpreters before deploy/restart:

```bash
# Development
.venv/bin/python -c "import sqlglot; print('dev', sqlglot.__version__)"

# Production (read-only check — must not be skipped)
.venv-production/bin/python -c "import sqlglot; print('prod', sqlglot.__version__)"
```

Success prints a version string (e.g. `30.40.0`). Failure looks like:

```text
ModuleNotFoundError: No module named 'sqlglot'
```

Also confirm the package project sees the dep:

```bash
.venv/bin/python -c "from importlib.metadata import version; print(version('sqlglot'))"
.venv-production/bin/python -c "from importlib.metadata import version; print(version('sqlglot'))"
```

## Sync procedure (operator)

When preflight fails on production, or after pulling a commit that bumps sqlglot:

1. Confirm declaration and lock locally:
   ```bash
   grep -n sqlglot pyproject.toml uv.lock | head
   .venv/bin/python -c "import sqlglot; print(sqlglot.__version__)"
   ```
2. Install into **production** venv explicitly (same constraint as the project):
   ```bash
   .venv-production/bin/python -m pip install 'sqlglot>=25.0.0'
   ```
   Prefer aligning to the locked wheel when possible:
   ```bash
   .venv-production/bin/python -m pip install 'sqlglot==30.40.0'
   ```
3. Re-run the preflight import check on `.venv-production`.
4. Only then restart services (owned by the deploy/Codex operator — not by
   implementation agents working this PR).

Development sync (if `.venv` is missing sqlglot):

```bash
.venv/bin/python -m pip install -e ".[dev]"
# or: uv sync
```

## Failure / recovery

| Symptom | Likely cause | Recovery |
|---|---|---|
| `ModuleNotFoundError: sqlglot` in prod logs / ask path | `.venv-production` never installed sqlglot after it became a hard runtime dep | Run sync procedure step 2–3; restart only after import OK |
| Dev tests fail on import | Stale `.venv` | `pip install -e ".[dev]"` or `uv sync` |
| Version skew (dev 30.x, prod missing/old) | Prod venv not updated with lock | Pin prod to locked version; re-preflight |
| Ask returns exclusion / parse errors after upgrade | Incompatible sqlglot major (unlikely above 25) | Re-check APIs used in `bi_api.py`; bump constraint + lock; retest `tests/platform/test_bi_api_routes.py` |

**Fail closed:** do not bypass document-exclusion repair or ship without the
import check. Financial correctness of XY/AS/TS/YX/ISC exclusions depends on
this AST path.
