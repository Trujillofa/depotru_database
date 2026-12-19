# BI production hardening plan

Status date: 2026-12-15. This plan is the execution record for the Vanna and Inbox BI hardening work. It does not authorize a merge or a deploy.

## Bases

| System | Remote head used as the worktree base | Production process |
|---|---|---|
| Database / Vanna / BFF | `origin/main` `218ad98` (PR #156) | Listeners `127.0.0.1:8084` and `127.0.0.1:8000` import `/home/yderf/Projects/depotru-bff-main` |
| Inbox | `origin/master` `c995dce` (PR #145) | `127.0.0.1:3010` runs `/home/yderf/Projects/depotru-inbox-prod` |

Dirty research checkouts were not edited. New work is on clean worktrees:

- `/home/yderf/Projects/depotru-database-wt/bi-harden-platform` branch `feat/bi-harden-platform`
- `/home/yderf/Projects/depotru-inbox-wt/bi-harden-e2e` branch `feat/bi-harden-e2e`

Neither branch tracks `main` or `master`.

## Phases

1. Audit the running listeners, audiences, and document exclusions. Confirm unauthenticated Inbox BI redirects to login and that a sales BFF audience cannot call `/v1/bi/*`.
2. Keep automatic Groq failover and add bounded failure tests. Compare one real local fallback answer with an independent read-only total.
3. Publish the metric dictionary and the read-only reference SQL used by the acceptance catalog.
4. Keep a 100-question Spanish catalog in Git. Run it offline on every pull request. Do not launch the paid live sample from CI.
5. Correct answer and error text so failures stay in Spanish and do not echo raw exceptions. Do not invent formulas for cartera, rotación, presupuesto, or flete.
6. Add a health check and an in-process status command. Alerts stay local unless an operator explicitly enables sending.
7. Time one closed-month manager data build and keep the 180 second Inbox timeout.
8. Add opt-in background report jobs. Leave the Inbox desk on the synchronous path.
9. Record what was executed, what was skipped, and what still needs a human admin session.

## Safety constraints that stay in force

- Read-only SQL. Canonical document exclusions remain `XY`, `AS`, `TS`, `YX`, `ISC`.
- `Audience.BI` is the only audience with `BI_INTERNAL`. `Audience.SALES` does not receive it.
- No writes to SmartBusiness, J3System, or ERP tables.
- No customer messages and no commercial transactions.
- Version-controlled artifacts do not contain raw financial totals, customer identifiers, or credentials.
- Production services are not restarted by this change set.
