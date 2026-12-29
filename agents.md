# Freeshard App Repository - Agent Guide

This document describes how to create, configure, and modify apps in the Freeshard app store. Each app lives in `apps/<app-name>/` and consists of a few key files.

## Repository Structure

```
apps/
  <app-name>/
    app_meta.json                  # App metadata and configuration
    docker-compose.yml.template    # Docker Compose template with Jinja-like variables
    icon.svg (or .png)             # App icon
    <app-name>.zip                 # Built artifact (auto-generated, do not edit)
    .env                           # Optional, for complex multi-service apps
inactive_apps/
  template/                        # Skeleton for new apps
  <app-name>/                      # Apps retired from the store
blocked_apps/
  README.md                        # Schema + procedure
  <app-name>.md                    # One file per analysed-and-blocked app
justfile                           # `just new-app <name>` scaffolds a new app
build_store_data.py                # Builds store_metadata.json and zip files
update.py                          # Checks GitHub releases for version updates
```

Retiring an app from the store means `git mv apps/<name> inactive_apps/<name>`:
the store build only reads `apps/`, so the app stops being published, while its
files stay for a later re-add. Shards that already installed it are untouched, but
they can no longer update or reinstall it from the store, and the blobs already
published stay in storage.

`blocked_apps/` documents candidates that were researched but did not
pass the inclusion criteria (non-FOSS license, no Docker image, paid
tier, etc.). See `blocked_apps/README.md` for the file schema. Written
automatically by the `/add-app` skill on every hard exit.

## Creating a New App

1. Run `just new-app <name>` to scaffold from the template.
2. Edit `apps/<name>/app_meta.json` - fill in all `$$edit$$` placeholders.
3. Edit `apps/<name>/docker-compose.yml.template` - set the correct image and configuration.
4. Add an icon file (`icon.svg` preferred, or `icon.png`).
5. Run `python -m build_store_data` to generate the zip and update store metadata.

The app name must be lowercase, using only letters, numbers, and dashes. It becomes the subdomain: `<name>.<shard-domain>`.

## app_meta.json Reference

```jsonc
{
  "v": "1.2",                           // Format version. Use "1.2" for new apps (supports homepage/upstream_repo). "1.1" and "1.0" also exist.
  "app_version": "1.0.0",               // App version string. Must match the docker image tag used in docker-compose.yml.template.
  "name": "my-app",                     // Unique identifier. Lowercase, letters/numbers/dashes only. Must match folder name.
  "pretty_name": "My App",              // Optional. Display name with proper casing. Defaults to titlecased name.
  "icon": "icon.svg",                   // Icon filename. Must exist in the app folder.
  "homepage": "https://example.com",    // Optional (v1.2+). App's homepage URL.
  "upstream_repo": "https://github.com/org/repo",  // Optional (v1.2+). GitHub repo for automatic update checking.

  "entrypoints": [                      // Required. At least one entrypoint.
    {
      "container_name": "my-app",       // Must match a container_name in docker-compose.yml.template.
      "container_port": 8080,           // The port the container listens on internally.
      "entrypoint_port": "http"         // "http" (maps to 443) or "mqtt" (maps to 8883).
    }
  ],

  "paths": {                            // Required. Access control rules by path prefix.
    "": {                               // Default/catch-all rule (empty string = all paths). Required.
      "access": "private",              // "private" (paired devices only), "public" (anyone), or "peer" (peer shards).
      "headers": {                      // Optional. Headers forwarded to the app.
        "X-Ptl-Client-Id": "{{ auth.client_id }}",
        "X-Ptl-Client-Name": "{{ auth.client_name }}",
        "X-Ptl-Client-Type": "{{ auth.client_type }}",
        "X-Ptl-User": "admin"           // Common pattern for auth-proxy: send a static username.
      }
    },
    "/public/": {                       // More specific prefixes take priority (longest match wins).
      "access": "public",
      "headers": {
        "X-Ptl-Client-Type": "{{ auth.client_type }}"
      }
    }
  },

  "lifecycle": {                        // Optional. Controls start/stop behavior.
    "always_on": false,                 // true = never auto-stop. Cannot be used with idle_time_for_shutdown.
    "idle_time_for_shutdown": 60        // Seconds of no HTTP traffic before auto-stop. Default: 60. Use higher values for apps with background tasks.
  },

  "minimum_portal_size": "s",           // Optional. Minimum shard size required. Omit for lightweight apps (defaults to "xs").

  "store_info": {                       // Required. App store display information.
    "description_short": "One-line description of the app.",
    "description_long": [               // Optional. Array of paragraphs (strings) or a single string.
      "First paragraph.",
      "Second paragraph."
    ],
    "hint": [                           // Optional. Array of usage hints shown to the user.
      "Tip: configure X before first use."
    ],
    "is_featured": false                // Optional. Whether to highlight in the app store.
  }
}
```

### Access Control Patterns

Most apps use one of these approaches:

**Fully private** (most common for single-user apps):
```json
"paths": { "": { "access": "private" } }
```

**Private with auth-proxy headers** (for apps that support reverse proxy auth):
```json
"paths": {
  "": {
    "access": "private",
    "headers": { "X-Ptl-User": "admin" }
  }
}
```
The app must be configured to trust the proxy header (see linkding, navidrome examples).

**Public with app-managed auth** (for apps with built-in user management):
```json
"paths": { "": { "access": "public" } }
```
Used when the app handles its own authentication (e.g., immich, affine).

**Mixed access** (private by default, some paths public):
```json
"paths": {
  "": { "access": "private" },
  "/share/": { "access": "public" },
  "/api/public/": { "access": "public" }
}
```

### Header Template Variables

Available in `paths[].headers` values:
- `{{ auth.client_type }}` - "terminal", "peer", or "anonymous"
- `{{ auth.client_id }}` - Cryptographic client identifier
- `{{ auth.client_name }}` - User-assigned client name

### Lifecycle Guidelines

- Simple web apps: `idle_time_for_shutdown: 60` (default)
- Apps with background processing: `idle_time_for_shutdown: 300` to `3600`
- IoT/messaging services (mosquitto, node-red): `always_on: true`
- Apps that take a long time to start: higher idle timeout to avoid frequent restarts

## docker-compose.yml.template Reference

Templates use Jinja-like `{{ variable }}` syntax. Variables are replaced at installation time.

### Template Variables

| Variable | Description | Example Value |
|---|---|---|
| `{{ portal.domain }}` | Shard's fully qualified domain | `8271dd.example.com` |
| `{{ portal.id }}` | Full shard hash-ID | `8271dd...` |
| `{{ portal.short_id }}` | First 6 chars of shard ID | `8271dd` |
| `{{ portal.public_key_pem }}` | Shard's public key (PEM) | `-----BEGIN PUBLIC KEY-----...` |
| `{{ fs.app_data }}` | App-specific persistent storage path | `/data/apps/my-app` |
| `{{ fs.all_app_data }}` | Parent directory of all app data | `/data/apps` |
| `{{ fs.shared }}` | Shared directory for inter-app data | `/data/shared` |
| `{{ secret('name') }}` | Per-app, per-shard secret; minted once and persisted on first use, stable across renders | `aB3...` (32 chars) |
| `{{ oidc.client_id }}` / `{{ oidc.client_secret }}` / `{{ oidc.issuer }}` | OIDC client the shard registers for this app; only populated when `app_meta.json` declares an `oidc` block and the shard has the provider enabled | — |

Use `secret('name')` for any value that must be unguessable and distinct per shard (DB passwords, admin credentials, session-signing keys) instead of deriving it from a public value like `portal.id`. Referencing the same name twice in one template yields the same value, so a credential shared between two services (e.g. an app and its sidecar) stays consistent.

### Minimal Template (simple single-container app)

```yaml
networks:
    portal:
        external: true

services:
    my-app:
        restart: always
        image: org/my-app:1.0.0
        container_name: my-app
        volumes:
        - "{{ fs.app_data }}/data:/data"
        environment:
        - BASE_URL=https://my-app.{{ portal.domain }}
        networks:
        - portal
```

### Template with Database (e.g., PostgreSQL + Redis)

```yaml
networks:
    portal:
        external: true
    my-app:

services:
    my-app:
        restart: always
        image: org/my-app:1.0.0
        container_name: my-app
        volumes:
        - "{{ fs.app_data }}/data:/app/data"
        environment:
        - DATABASE_URL=postgres://myapp:myapp@my-app-postgres:5432/myapp
        - REDIS_URL=redis://my-app-redis:6379
        - BASE_URL=https://my-app.{{ portal.domain }}
        depends_on:
        - my-app-postgres
        - my-app-redis
        networks:
        - portal
        - my-app

    my-app-postgres:
        restart: always
        image: postgres:16
        container_name: my-app-postgres
        volumes:
        - "{{ fs.app_data }}/pgdata:/var/lib/postgresql/data"
        environment:
        - POSTGRES_USER=myapp
        - POSTGRES_PASSWORD=myapp
        - POSTGRES_DB=myapp
        networks:
        - my-app

    my-app-redis:
        restart: always
        image: redis:7-alpine
        container_name: my-app-redis
        networks:
        - my-app
```

### Key Rules

1. **Portal network**: Every template must declare the `portal` external network. All containers that need to be reachable (by the reverse proxy or by other apps) must join it.
2. **Container names**: Every service must have an explicit `container_name`. The main service's container_name must match the `entrypoints[].container_name` in app_meta.json.
3. **Supporting services**: Name them `<app-name>-<service>` (e.g., `paperless-redis`, `affine-postgres`).
4. **Volumes**: Use `{{ fs.app_data }}/...` for app-specific persistent data. Use `{{ fs.shared }}/...` for shared user data (documents, music, pictures, media).
5. **restart**: Always set to `always` (or `unless-stopped`). Use `restart: no` only for one-shot init/migration containers.
6. **Image tags**: Pin to a specific version matching `app_version` in app_meta.json. Do not use `latest`.
7. **Internal networking**: Supporting services (databases, caches) can reference each other by container_name since they're on the same network.
8. **Docker socket**: Can be mounted read-only if needed: `/var/run/docker.sock:/var/run/docker.sock:ro` (used by dozzle).
9. **Private networks**: For multi-service apps, only the entrypoint container should join the `portal` network. Create an additional private network (named after the app) for internal communication between all services. The entrypoint container joins both networks; supporting services join only the private network. See immich for examples.

### Common Shared Directory Paths

- `{{ fs.shared }}/documents` - Documents (used by paperless-ngx)
- `{{ fs.shared }}/music` - Music files (used by navidrome)
- `{{ fs.shared }}/pictures` - Photos (used by immich, photoprism)
- `{{ fs.shared }}/media` - General media

### Environment Variable Patterns

- **Base URL**: `BASE_URL=https://<name>.{{ portal.domain }}`
- **Disable telemetry**: Most apps have a telemetry opt-out env var - always disable it.
- **Auto-login / auth-proxy**: When using `private` access with header-based auth, configure the app to trust the proxy and auto-login. Examples:
  - linkding: `LD_ENABLE_AUTH_PROXY=True`, `LD_AUTH_PROXY_USERNAME_HEADER=HTTP_X_PTL_USER`
  - navidrome: `ND_REVERSEPROXYUSERHEADER=X-Ptl-User`, `ND_REVERSEPROXYWHITELIST=0.0.0.0/0`
  - paperless-ngx: `PAPERLESS_AUTO_LOGIN_USERNAME=admin`

## Sidecar Containers

A **sidecar** is a tiny, idempotent container templated into a specific
app's own `docker-compose.yml.template` that reconciles state against that
app's own API to do setup/migration work the app itself doesn't do on its
own. Lifetime is a per-sidecar choice, not a pipeline-wide rule:

- **One-shot** — runs a single reconcile pass, then exits cleanly
  (`restart: "no"`).
- **Long-lived** — keeps running, reconciling on an internal loop or poll
  (`restart: always`). Useful when whatever the sidecar reacts to can happen
  while the app is already running and nothing restarts the app's stack to
  catch it — e.g. creating an app account when a family member is added to
  the shard.

Only the compose wiring and the container's own entrypoint differ between
the two; everything else below — idempotency, the exit/log contract,
versioning and publishing — applies to both. Each sidecar is app-specific —
there is no shared base image or shared sidecar repo, because the APIs
sidecars talk to (e.g. Paperless's Django/allauth API vs. Immich's admin
API) share nothing worth abstracting over.

This is the contract every sidecar is expected to follow. It exists because
the pipeline that builds and publishes sidecar images
(`.github/workflows/sidecars.yml`) ships before any real sidecar does — see
`sidecar-template/sidecar/` for a minimal worked example of the one-shot
shape that exercises the same contract without talking to any real app.

### Code location

```
apps/<app>/sidecar/
  Dockerfile
  VERSION
  <script(s)>
```

Lives next to that app's own `app_meta.json` and `docker-compose.yml.template`
inside `apps/<app>/`, not in a separate repo.

### Language and image

Python, stdlib only (`urllib`, `json` — no `requests` or other pip
dependencies), on `python:3.13-alpine`. Deliberately not distroless: these
run unattended on customer shards, and a failed sidecar needs
`docker exec`-level debuggability (a shell, `python3` on PATH) more than the
~15MB a distroless base would save.

That tradeoff was reasoned about for the one-shot shape, where the container
is only resident for the length of one reconcile pass — image size on disk
is what matters there. A long-lived sidecar stays resident for the shard's
uptime instead, so its dominant sizing criterion is runtime memory
footprint, not image size. Don't assume the one-shot reasoning above carries
over unchanged: benchmark the actual resident footprint of the stdlib-only
Python baseline before committing to it for a long-lived sidecar.

### Versioning and publishing

Each sidecar's own `VERSION` file holds its current version (e.g. `0.1.0`).
`.github/workflows/sidecars.yml` builds and pushes
`ghcr.io/freeshardbase/<app>-sidecar:<version>` whenever a push to `main`
changes files under that sidecar's directory, tagged with whatever
`VERSION` says. There is no CI auto-`latest` tag — a new published version
is always a deliberate bump to `VERSION`, committed to `main` like any other
change. The workflow will refuse to publish a version tag that already
exists in the registry, so publishing a change requires bumping `VERSION`
first.

Bump `VERSION` in the same PR that changes the sidecar's files. The workflow
also publishes on pull requests, so a PR can be smoke-tested with its real
image, and it refuses a second push of the same tag with different content.
A follow-up commit that changes the sidecar again on an open PR therefore
needs another bump too.

### Compose wiring contract

An app that adopts a sidecar wires it into its own
`docker-compose.yml.template` as a normal service, with two required
settings:

- **Lifetime, via `restart`** — `"no"` for a one-shot sidecar: it must not
  restart-loop after a clean exit. The render context re-runs
  `docker compose up` on every app startup, so the sidecar container itself
  runs again on every start; `restart: "no"` just stops Docker from
  respawning it *within* a single run after it has already exited 0.
  `always` for a long-lived sidecar: the container keeps running and
  reconciling on its own internal loop/poll, and a crash gets the same
  automatic restart any other long-lived compose service gets.
- `depends_on: { <app-service>: { condition: service_healthy } }` — the
  sidecar must not start running against the app before the app is actually
  ready to answer, for either shape. This means **any app adopting a
  sidecar needs a healthcheck defined on its own service first** — that's a
  prerequisite of adopting a sidecar, not something the sidecar pipeline
  adds for you. Note this only gates the container's initial start: nothing
  re-checks `service_healthy` once the stack is up, so a long-lived
  sidecar's own loop still needs to tolerate the app being briefly
  unreachable afterwards (a restart, maintenance, etc.) — see the exit/log
  contract below for how that failure gets handled.

**Config the app reads only at startup goes in a one-shot init service the
app depends on, not in the sidecar's live loop.** If the sidecar writes a
file the app reads only when it boots (SilverBullet's `authentication.json`
is one), run that write in a one-shot service from the same image, with
`restart: "no"`, and give the app
`depends_on: { <init-service>: { condition: service_completed_successfully } }`.
The init service always exits 0 (log the failure instead), so it never
blocks the app from starting. The reason: uninstalling an app deletes its
OIDC client on the shard but keeps its data folder, and a reinstall
registers a new client. A sidecar that rewrites the file after the app has
booted leaves the app on the deleted client (`invalid_client` at sign-in)
until its next restart. See `apps/silverbullet/` for the reference.

Example (one-shot):

```yaml
services:
  my-app:
    # ... existing service ...
    healthcheck:
      test: ["CMD", "curl", "-f", "http://localhost:8080/health"]
      interval: 10s
      timeout: 5s
      retries: 10

  my-app-sidecar:
    image: ghcr.io/freeshardbase/my-app-sidecar:0.1.0
    container_name: my-app-sidecar
    restart: "no"
    depends_on:
      my-app:
        condition: service_healthy
    environment:
      - BASE_URL=http://my-app:8080
    networks:
      - my-app
```

For a long-lived sidecar, the wiring is identical except for the `restart`
line (the container's own entrypoint also differs — a loop instead of a
single pass, see the exit/log contract below):

```yaml
  my-app-sidecar:
    image: ghcr.io/freeshardbase/my-app-sidecar:0.1.0
    container_name: my-app-sidecar
    restart: always
    depends_on:
      my-app:
        condition: service_healthy
    environment:
      - BASE_URL=http://my-app:8080
    networks:
      - my-app
```

### Idempotency contract

A sidecar does not blindly apply its change on every reconcile pass — it:

1. **GET**s the current state from the target app's own API.
2. **Compare**s it against the desired state.
3. **PATCH**es only on mismatch.

If the state is already correct, that is a clean, successful pass — not an
error. This is what makes it safe to repeat the check: a one-shot sidecar
exits 0 and the next pass is simply the next container run (the app's next
startup); a long-lived sidecar loops back and reconciles again on its own
schedule.

### Exit and log contract

Every reconcile pass — the entire lifetime of a one-shot run, or one
iteration of a long-lived sidecar's loop — has exactly three possible
outcomes:

| Outcome | Log line |
|---|---|
| Nothing to do yet (already correct, or precondition not met) | `INFO` describing what was checked |
| Applied a change | `INFO` naming what changed |
| Real failure (couldn't reach the app, patch rejected, etc.) | `ERROR` describing the failure |

How a pass's outcome maps onto the process depends on the shape:

- **One-shot** — the pass is the whole process: nothing-to-do and
  applied-a-change both exit `0`; a real failure exits non-zero.
- **Long-lived** — nothing-to-do and applied-a-change are logged and the
  loop continues; the process never exits on either of those outcomes. A
  real failure is logged as `ERROR`, and whether the sidecar retries on the
  next pass or exits (letting `restart: always` restart the container with
  a clean slate) is the sidecar's own call — retry for a failure that looks
  transient (e.g. the app briefly unreachable), exit for one that doesn't.

A sidecar should log to stdout/stderr (no file logging) so `docker logs`
and `docker compose logs` show the outcome directly, for either shape.

### Reference implementation

`sidecar-template/sidecar/` is a minimal, no-op sidecar that follows this
contract exactly (`get_current_state`/`apply_patch`, GET-compare-PATCH,
three-outcome exit/log). It exemplifies the **one-shot** shape specifically:
`main()` runs a single reconcile pass and returns. A long-lived sidecar
follows the same GET-compare-PATCH and three-outcome contract but wraps that
pass in its own loop/poll instead of returning after one; there is no
long-lived reference implementation yet (real future work, not this doc).
It exists only to validate the build/publish pipeline end-to-end before any
real sidecar exists; copy its shape rather than its content when writing a
real one — and if that real one is long-lived, copy the reconcile logic's
shape, not its one-shot lifetime. It is **not** inside `apps/` —
`build_store_data.py` and `update/update.py` both iterate every directory
under `apps/` expecting a real `app_meta.json`, and the template is not an
installable app.

### Talking to the DB instead of the API (exception)

A sidecar reconciles against its app's own **API**, never its database — the
API enforces the app's own invariants, a raw DB write bypasses them. One
narrow exception is allowed: a **one-time bootstrap** that cannot be done
through the API at all, because the API has no unauthenticated path to the
privilege the sidecar needs.

Immich is the motivating case. Its admin API needs an authenticated admin
session, and on an already-provisioned shard the only admin's password was
chosen by the owner and is unknown to Freeshard; Immich offers no way to mint
an API key or reset that password out of band. So Immich's app ships a
separate one-shot job (`immich-oidc-bootstrap` in its compose template) that
uses `psql` against the pinned Postgres image to seed a single throwaway admin
API key, which the sidecar then uses to create its own `freeshard-system`
account and immediately deletes again. Everything after that bootstrap goes
through the API as normal.

Rules for such a bootstrap, so the exception stays safe:

- It is a **separate** service, not the sidecar itself — the sidecar stays
  stdlib-only and API-only.
- It must **never gate the app's own service start** (no `depends_on` from the
  app onto it) and must **log and exit 0 on any error**, so a future schema
  change can at worst delay the setup work, never take the app down.
- It depends on the app's internal DB schema, which is not a public contract.
  Pin the assumed tables/columns in a comment and treat them as verify-on-bump.

### Consumers

The sidecars patch an app's admin account to the shard owner's verified
email so the app's native OIDC auto-link fires on first login.
`apps/paperless-ngx/sidecar/` and `apps/immich/sidecar/` are both real,
long-lived consumers that also reconcile existing shards, not just fresh
installs. Immich's is paired with the one-time DB bootstrap described above.

## Version Updates

Updates run via the `/update-apps` skill (`.claude/skills/update-apps/`). The skill orchestrates `update/update.py` and reasons over breaking-change candidates.

Flow on a single run:

1. `python3 update/update.py check --json` polls every app's `apps/<name>/update_check.py` in parallel, writes `update/update_info/latest_check.json`.
2. Skill classifies each outdated app: clean patch/minor without "breaking" notes and without non-trivial upstream-compose changes → AUTO. Anything else → candidate; the skill judges per app and picks AUTO or REVIEW.
3. `python3 update/update.py apply <app> <ver> --auto|--review --branch-ts <ts>` rewrites version strings, runs `docker compose pull --dry-run`, commits onto `updates/<iso-ts>` with message `update <app> from <old> to <new> [AUTO|REVIEW]`.
4. Skill opens a PR; GH `preview` job builds `updated_apps.zip`, uploads to `app-store/updates/<iso-ts>/updated_apps.zip`, comments the URL.
5. User downloads bundle, smoke-installs on a fresh shard, merges PR.

### How updates reach shards

App updates on a shard are manual. Merging a PR publishes the new versions to the app store and changes nothing on any shard. The shard owner sees the update in the shard UI (Sundial) and has to click to apply it; applying it reinstalls the app from the store entry, keeping its data.

Sundial offers an update only when the installed `app_version` differs from the store's. A fix that changes an app's config but keeps `app_version` (a port, a path, an env var) therefore reaches new installs only: shards that already installed that version are never offered it. Sundial shows Reinstall only for an app in `error` state, so an app that is `running` but broken stays broken until the owner reinstalls it through the API (`POST /core/protected/apps/<name>/reinstall`) or the next upstream release bumps `app_version`. Weigh this before merging a version bump that might need a follow-up fix.

### Smoke-testing a bundle

`update/smoke_test.py <bundle>` runs step 5 unattended against a throwaway shard:

```bash
uv run update/smoke_test.py https://storageaccountportab0da.blob.core.windows.net/app-store/updates/<ts>/updated_apps.zip
```

It is the one script under `update/` with a dependency (httpx), declared in a PEP 723
header, so `uv run` installs it on the fly and the repo still needs no manifest.

Shards it assigns are stamped with the owner email `clayde@vtettenborn.net`, which makes
test shards obvious in the controller UI. It has to be a **routable** address. The core
validates the owner email the controller hands it, and an unroutable one is not merely
ignored: on core 0.40.5 it bricked the shard. `enrich_identity_from_profile` fires on the
first pairing, writes the address into the identity row and only then validates it, so
every later read of that row raises and the shard can never be paired. A reserved TLD such
as `.invalid` (RFC 2606) is rejected by exactly that check. See diagnostic
`8d52dbf2-6a5b-4ba1-818f-e6053943947c` and FreeshardBase/freeshard-controller#229.

Every run saves its terminal JWT to `update/smoke_test_session.json` (gitignored,
mode 600), so the shard stays reachable after the run finishes — for poking at an app
that failed, reading logs, or installing something by hand:

```bash
uv run update/smoke_test.py <bundle> --domain abc123.freeshard.cloud
```

The token is what pairing produced and is valid for ten years, but the shard itself is
gone 24h after assignment, so the file goes stale quickly and holds nothing of value
once it has.

Without a saved session (a different machine, a shard someone else created), attach with
a pairing code instead:

```bash
uv run update/smoke_test.py <bundle> --domain abc123.freeshard.cloud --pairing-code <code>
```

Pairing codes are single-use; issue a fresh one per attach from the controller
(`GET /api/shards/<db_id>/pairing_code`, needs the `SUPPORT_SHARD` permission).

It assigns a trial shard (`POST /api/shards/assign_trial` on the controller — no
auth, returns domain plus a single-use pairing code), pairs as a terminal, removes
the apps a fresh shard ships with, then per app installs the zip, waits for the
install to finish and requests `https://<app>.<domain>/` until it answers. It logs
progress and per-phase durations, prints a table, and exits non-zero if any app
failed. The shard's hash-id is printed so a new pairing code can be issued from the
controller to inspect it by hand; the shard deletes itself 24h after assignment.

Deliberately not a CI job: a run takes tens of minutes and consumes a standby shard.

A 200 is not automatically a pass. Traefik's dynamic config carries a catch-all
`PathPrefix("/")` router for the web terminal with no host constraint, so **any**
subdomain without a router of its own answers 200 with the terminal's page —
`nonexistent-app.<shard>` included. The script fingerprints the terminal before
installing anything and treats a body matching it as "no route yet", not success.

Three further responses while an app boots are expected and none means a broken app: the
core's splash page with the upstream's 502/503, a 404 (the app has no Traefik router
yet — still queued, in ERROR, or the shared dynamic config was mid-rewrite), and a
connection error during a Traefik reload. The splash always carries the error status,
never 200, so a 2xx can only come from the app. On a 404 the script asks the core for
the app's status and only fails when it is ERROR. Keep `--poll-interval` below 5s:
that is the shard's `RECENT_ACCESS_GRACE`, within which the memory-pressure tier will
not demote the app being tested.

`--keep-installed` skips the per-app uninstall so a run doubles as a memory-pressure
test. Only meaningful on a shard with `apps.lifecycle.pause_enabled` on; it is off by
default in the core, and without it nothing reclaims memory within a run.

### Per-app `update_check.py`

Every app folder has `update_check.py` defining `def check(current_version: str) -> dict` returning:

- `latest_version` (required, matches docker tag format)
- `release_notes_url` (optional)
- `release_body` (optional; release notes text used for "breaking" scan)
- `upstream_compose_url` (optional; raw URL of upstream docker-compose, may contain `{version}` placeholder)

**Wire `upstream_compose_url` for stateful / multi-image apps** (those with a bundled
postgres/redis/etc.). The version bumper only string-replaces the app's own version, so a
supporting image that upstream bumps independently (e.g. immich's postgres/vector-extension
image) silently drifts in our frozen template. When the URL is set, the check fetches the
upstream compose at the old and new versions and `compose_diff` flags any change beyond the
app-version bump (supporting-image tag or structural change) → forces REVIEW. A stale DB
image is what caused the immich pgvecto.rs outage; this is the guard against a repeat. Only
wire it for upstreams that publish a version-pinned compose.

The diff has a blind spot worth knowing: it compares upstream's compose at the **old** and
**new** version of the current bump, so it only ever catches drift that upstream introduces
*inside that range*. If upstream changed a supporting image at some earlier point and we
never followed, the diff is empty forever after and the drift stays invisible. Catching that
needs a direct comparison of our template against upstream's compose at the version we are
moving to — worth doing whenever an app's supporting image looks old (2026-08-24: immich sat
on `redis:6.2-alpine` while upstream had long since moved to `valkey:9`; titra is still on
`mongo:5.0` against upstream's `mongo:7.0`).

Wired: immich, paperless-ngx, titra. Deliberately NOT wired (and why):
- `affine` — uses the mutable `:stable` tag, `check()` raises `NotImplementedError`; no version
  detection, so the diff never runs.
- `joplin-server` — `OptOut` (manual updates); the diff never runs.
- `overleaf` — no version-pinned compose in the main repo (prod compose lives in
  `overleaf/toolkit`, not tagged to the sharelatex image version).
- `photoprism` — date-stamp image tags (`YYMMDD`) with no matching per-version git compose.

Use helpers from `update/update_lib.py`: `latest_github_release`, `latest_dockerhub_tag`, `latest_ghcr_tag`, `latest_lscr_tag`. For weird tag schemes, write whatever logic the app needs — the script is the escape hatch.

If an image has no resolvable tag pattern, the script may raise `NotImplementedError`; the orchestrator reports it as `error` and the run continues.

For apps whose updates must be done manually — self-built images (e.g. `mosquitto`), or upstreams whose Docker tags are unreliable for auto-detection (e.g. `joplin-server`, where Docker Hub publishes prerelease tags without flagging them) — raise `update.update_lib.OptOut("<reason>")` instead. The orchestrator reports them as `opt_out` (distinct from `error`) with the reason string preserved, so the choice stays discoverable in every check run.

## Checklist for Adding a New App

- [ ] `just new-app <name>`
- [ ] Find the app's Docker image (Docker Hub, ghcr.io, etc.) and determine the correct image name and tag format
- [ ] Edit `docker-compose.yml.template`: set image, container_name, volumes, environment, networks
- [ ] Edit `app_meta.json`: set app_version, name, pretty_name, icon, entrypoints (correct port), paths, lifecycle, store_info
- [ ] Set `upstream_repo` if the app is on GitHub (enables auto-updates)
- [ ] Add an icon file (SVG preferred)
- [ ] If the app needs auth-proxy support, configure the appropriate environment variables
- [ ] If the app needs shared data (media, documents), mount `{{ fs.shared }}/...`
- [ ] If the app is resource-heavy, set `minimum_portal_size: "s"`
- [ ] If the app needs to run continuously (IoT, messaging), set `always_on: true`
- [ ] Disable telemetry/analytics via environment variables if the app supports it
- [ ] Run `python -m build_store_data` to generate the zip

## Checklist for Modifying an Existing App

- [ ] Read the current `app_meta.json` and `docker-compose.yml.template`
- [ ] Make changes
- [ ] Ensure `app_version` in app_meta.json matches the image tag in docker-compose.yml.template
- [ ] Run `python -m build_store_data` to regenerate the zip

## Commits

[Scoped Commits](https://scopedcommits.com/): `<scope>: <description>`. The scope is the area of the tree the change touches, never a change type — write `overleaf: pin mongo:8.0.4 — 8.0.x guard crashes on kernel 6.19+`, not `fix(overleaf): ...`. Body and trailers are optional; a change's reasoning belongs in the body, not in a code comment.

Scopes for this repo: the app's own name for anything under `apps/` (`overleaf`, `photoprism`, `affine`, …), plus `update` `docs` `ci` `meta`

`meta` covers repo-level files (agents.md, README, justfile). For a change spanning several scopes, use a broader one, list two comma-separated, or use `treewide`. Merges, reverts and generated commits (`update <app> from <old> to <new> [AUTO]`) keep their own format. Don't generate a changelog from the commit log — release notes come from merged PRs.
