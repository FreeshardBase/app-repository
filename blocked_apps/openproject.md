# OpenProject

**Blocked:** 2026-12-08
**Exit code:** reject
**Reason:** Integrable but not worth carrying — a "usable with caveats" (level 2) app whose UX wart (own login screen, no free shard SSO) and resource cost (>2GB idle, large shard required) outweigh the value. Deliberate product decision at the ambiguity gate, not a platform incompatibility.

| Field | Value |
|---|---|
| Homepage | https://www.openproject.org |
| Upstream repo | https://github.com/opf/openproject |
| License | GPL-3.0 (foss) |
| Image | openproject/openproject:18.0.1 |
| Description | Open-source project management: work packages, Gantt charts, agile boards, time tracking and team collaboration. |
| Paid | false (Community Edition free; Enterprise add-ons paid) |
| Auth-proxy | not supported (and OIDC/SAML are Enterprise-only, so no free shard SSO) |

## Reason for block

Not a hard platform incompatibility — OpenProject passes every hard gate: GPL-3.0 (foss), free Community Edition, official multi-arch image `openproject/openproject:18.0.1` (`docker manifest inspect` verified, amd64 + arm64), and an in-browser first-run admin bootstrap (seeded `admin`/`admin`, no `docker exec`), so no exit a/b/f/j fires. A fully self-contained single-container integration was drafted and ready to scaffold (see research notes below).

Rejected at the ambiguity gate on 2026-12-08 as a product decision, for two reasons:

- **UX wart.** OpenProject Community Edition has no reverse-proxy header auto-login, and both OIDC and SAML SSO are gated behind its paid Enterprise edition. It therefore cannot fold into shard login the way most Freeshard apps do: every user keeps a separate OpenProject account behind the pairing wall and logs in at OpenProject's own login screen. That is the "login screen" roughness Freeshard integration explicitly tries to avoid.
- **Resource cost.** The all-in-one image runs Puma, multiple background workers, cron, PostgreSQL 18 and memcached under one supervisor; idle RAM is realistically >2GB (`resource_class_estimate: l`, `minimum_portal_size: l`), and first boot (migrations + seeding) is minutes-long. Heavy to carry for a single-user project-management tool.

**Unblock condition:** reconsider if OpenProject makes OIDC/SSO available in the Community Edition (removing the login wart) — the resource cost would remain, so it would still only suit large shards. Delete this file and re-run `/add-app openproject` if so.

## Research notes

Full self-contained integration was drafted before the gate; key findings preserved here so a reconsider is a paste, not a fresh integration.

### Image & packaging (drafted: all-in-one, self-contained)

- Official `openproject/openproject` on Docker Hub (publisher `opf`, the upstream org; ~6.8M pulls; referenced throughout official docs). `:latest` does NOT exist — pin a version. Both `:18` and `:18.0.1` exist, multi-arch (amd64 + arm64). Latest release v18.0.1, 2026-12-03; releases are normal (not all-prerelease).
- GitHub release tags carry a leading `v` (`v18.0.1`) while Docker tags omit it → `update_check.py` uses `latest_github_release("opf/openproject", filter_regex=r"^v\d+\.\d+\.\d+$")` and `rel["tag_name"].lstrip("v")`.
- The all-in-one image **bundles its own PostgreSQL 18 (with pgvector) and memcached** under a supervisor. External Postgres is possible via `DATABASE_URL=postgres://...`, but **no documented flag confirms the bundled PG stops in that mode** — so the drafted integration ran self-contained (bundled PG + memcached) and persisted the data volumes. A split app + separate-Postgres layout (dawarich/umami pattern) was considered but rejected as unverified. Memcached is not mandatory (default cache is `:file_store`).
- Rejected alternative: the `opf/openproject-deploy` docker-compose stack (splits web/worker/cron/seeder/proxy/db) — more containers to orchestrate; the all-in-one is simpler for the shard model. Its compose examples also pin older `postgres:13`/`postgres:10` vs the all-in-one's PG 18. No GHCR/quay official image found.

### Drafted compose template

```yaml
networks:
    portal:
        external: true
services:
    openproject:
        restart: always
        image: openproject/openproject:18.0.1
        container_name: openproject
        volumes:
        - "{{ fs.app_data }}/pgdata:/var/openproject/pgdata"
        - "{{ fs.app_data }}/assets:/var/openproject/assets"
        environment:
        - SECRET_KEY_BASE={{ secret('secret_key_base') }}
        - OPENPROJECT_HOST__NAME=openproject.{{ portal.domain }}
        - OPENPROJECT_HTTPS=false
        - OPENPROJECT_HSTS=false
        - OPENPROJECT_SECURITY__BADGE__DISPLAYED=false
        networks:
        - portal
```

Drafted `app_meta.json`: `v1.2`, port 80, `paths[""]: private` (no headers — the app ignores them), `lifecycle.idle_time_for_shutdown: 3600` (owner-only, no public endpoint forces `always_on`; 1h timeout frees the >2GB when idle while keeping slow cold-starts infrequent), `minimum_portal_size: "l"`, `minimum_freeshard_version: ">=0.41.3"` (for `secret()`).

### Env / proxy notes

- `SECRET_KEY_BASE` mandatory and must stay stable across restarts (image refuses to boot with a weak/missing key) → `secret('secret_key_base')`.
- `OPENPROJECT_HOST__NAME` must equal the external host or links/redirects break.
- `OPENPROJECT_HTTPS=false` + `OPENPROJECT_HSTS=false` required behind the shard's TLS-terminating HTTP proxy (docs "strongly discourage" this in production; acceptable here, but it disables in-app secure-cookie enforcement).
- Persist `/var/openproject/pgdata` (bundled DB) and `/var/openproject/assets` (uploaded attachments). Attachments are project-private, not general user files → no `fs.shared` mapping.

### First-run bootstrap

Seeds a default admin on first boot: login `admin`, password `admin`, via the web UI (no `docker exec`). Historically forces a password change on first admin login (not explicitly confirmed in docs). In-browser, so compatible with the "no manual post-install shell config" rule.

### Auth / SSO (the wart)

OIDC (`OPENPROJECT_OPENID__CONNECT_<PROVIDER>_...`), SAML, LDAP group sync and SCIM are all Enterprise-only (paid). Community Edition has internal accounts, plain LDAP and Kerberos only. No reverse-proxy header auto-login env var exists (only a Kerberos-via-Apache header-trust mention). → users hit OpenProject's own login screen; Freeshard's injected identity headers are not trusted.

### Telemetry

No single switch. `OPENPROJECT_SECURITY__BADGE__DISPLAYED=false` suppresses the admin-facing outbound version-check badge. Other telemetry/metrics toggles (`OPENTELEMETRY`, `METRICS`, `STATSD`, AppSignal) are off by default.

### Open live-test items (were flagged, never run)

- Bind-mount permissions: the all-in-one entrypoint runs as root and chowns `/var/openproject` before dropping privileges, so root-owned bind mounts should be fine without `user: "0:0"` — unverified.
- Whether external-Postgres mode (`DATABASE_URL`) actually disables the bundled PG — unverified; not relied upon.

### Screenshots / media

Not collected within budget. Candidates: product screenshots on https://www.openproject.org/ and the GitHub README (https://github.com/opf/openproject).
