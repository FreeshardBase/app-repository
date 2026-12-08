# BlueSpice

**Blocked:** 2026-12-08
**Exit code:** reject
**Reason:** Integrable but not worth carrying — the free edition passes every hard gate, but its UX wart (no delegated SSO in free, so a separate per-shard admin login) and resource cost (multi-container stack, >2GB idle, large shard required) disqualify it for now. Deliberate product decision at the ambiguity gate, not a platform incompatibility.

| Field | Value |
|---|---|
| Homepage | https://bluespice.com/ |
| Upstream repo | https://github.com/hallowelt/bluespice-deploy |
| License | GPL-3.0 (foss) |
| Image | bluespice/wiki:5.2.8 |
| Description | MediaWiki-based enterprise wiki for team knowledge bases, documentation and quality management. |
| Paid | false (free edition runs without a license key; Pro/Farm/Cloud editions paid) |
| Auth-proxy | not supported (and OIDC/SAML extensions are not bundled in the free edition, so no free shard SSO) |

## Reason for block

Not a hard platform incompatibility — BlueSpice's free edition passes every hard gate: GPL-3.0 (foss), free with no license key or registry login, official image `bluespice/wiki:5.2.8` (`docker manifest inspect` verified), and an env-driven first-run admin bootstrap (`WIKI_INITIAL_ADMIN_USER`/`WIKI_INITIAL_ADMIN_PASS` consumed by a one-shot installer container, no `docker exec`), so no exit a/b/f/j fires.

Rejected at the ambiguity gate on 2026-12-08 as a product decision, for two reasons:

- **UX wart.** The free edition has no delegated SSO. BlueSpice's own reference pages confirm `PluggableAuth`, `OpenIDConnect` and `SimpleSAMLphp` are explicitly **not bundled in free** (they ship, deactivated, only in Pro/Farm/Cloud); the `INTERNAL_SIMPLESAMLPHP_*` secrets and SAML scaffold in the free image are inert because the consuming extensions are absent. `Extension:OAuth` is present but makes MediaWiki an OAuth *provider*, not a relying party. There is no reverse-proxy header auto-login either. So it cannot fold into shard login the way most Freeshard apps do — every user keeps a separate BlueSpice admin/account login behind the pairing wall. Delegated Freeshard-OIDC login is only reachable by building and maintaining a *custom forked image* with the extensions added, which is out of step with the app-repo's pin-upstream-image model.
- **Resource cost.** The current (v5) free edition is a multi-container orchestrated stack, not a single image: wiki-web + wiki-task + one-shot installer (all `bluespice/wiki`), plus MariaDB, OpenSearch, cache, pdf, formula and diagram services — ~8 containers. OpenSearch and MariaDB are both memory-hungry (compose pins `innodb-buffer-pool-size=1G` and an OpenSearch JVM heap), so `resource_class_estimate: l` / `minimum_portal_size: l`, realistically >2GB idle RAM. Heavy to carry for a single-user wiki, and integration would require flattening the upstream layered compose, dropping its nginx-proxy (binds 80/443, mounts docker.sock), and rewiring service hostnames.

The one simple alternative — the single-container `bluespice/bluespice-free:4.5.2` (BlueSpice 4, 1.3M pulls) — was not chosen because it is frozen/EOL (last pushed 2024-09-13), so it would ship stale software with unpatched CVEs.

**Unblock condition:** reconsider if BlueSpice makes a delegated SSO extension available in the free edition (removing the login wart) — the resource cost would remain, so it would still only suit large shards. Separately, if a maintained custom image with `PluggableAuth` + `OpenIDConnect` is ever judged worth the ongoing burden, that is a distinct decision that would also lift this block. Delete this file and re-run `/add-app bluespice` if so.

## Research notes

Full research preserved here so a reconsider is a paste, not a fresh integration.

### Edition / license / single-vs-multi container (the decisive question)
- **Free edition = FOSS, GPL-3.0, no license key, public images.** The `hallowelt/bluespice-deploy` repo and all `hallowelt/docker-bluespice-*` image repos are GPL-3.0. The `free` edition pulls public `bluespice/*` images from Docker Hub with no auth. The `bluespice-deploy` launcher script only performs `docker login docker.bluespice.com` when `EDITION` is `pro` or `farm` — those are the paid, private-registry editions. So the free edition runs without any license key or registry credentials.
- **Two distinct free distributions exist:**
  1. `bluespice/bluespice-free` — a **single all-in-one container** (BlueSpice 4). Massive adoption (1.34M pulls) and easiest to integrate, but its latest tag is `4.5.2`, last published **2024-09-13** — frozen/abandoned at v4. Admin via `BS_USER`/`BS_PASSWORD`, builds with `HTTP_PORT`/`HTTPS_PORT`.
  2. `bluespice-deploy` v5 stack — **multi-container**, actively maintained (release 5.2.8, 2026-11-26; default branch `5.2.x`). This is the current product.
- **Free edition v5 is multi-container.** From the compose files the free stack is: `proxy` (nginx-proxy, dropped on Freeshard) + `wiki-installer` (one-shot) + `wiki-web` (the HTTP entrypoint) + `wiki-task` (background jobs) — all three from the same `bluespice/wiki` image — plus `database` (MariaDB/MySQL), `search` (OpenSearch), `cache`, `pdf`, `formula`, `diagram`. Optional add-ons gated by env flags: `wire`, `chat`, `ai`, `clamav` (ANTIVIRUS), `collabpads` (pro/farm only).

### Container HTTP port
- **9090.** `wiki-web` is exposed to the nginx-proxy with `VIRTUAL_PORT: 9090`. `WIKI_PORT=443` in the env is only the *public* port used for URL generation, not the container's listen port. Freeshard's entrypoint should target `wiki-web` container port **9090**.

### First-run setup (admin user — no shell needed)
- The wiki image supports `WIKI_INITIAL_ADMIN_USER` (default `Admin`) and `WIKI_INITIAL_ADMIN_PASS` (random if unset) env vars, consumed by the one-shot `wiki-installer`. So an admin can be provisioned purely via compose env — **no `docker exec` / manual web setup wizard required**. A random password is written to `initialAdminPassword` inside the data volume if not set; set it explicitly (e.g. via `secret()`) so it's known.

### Auth-proxy / SSO (the wart)
- **No delegated SSO in free.** BlueSpice's own Helpdesk reference pages (en.wiki.bluespice.com) confirm: `PluggableAuth`, `OpenIDConnect` and `SimpleSAMLphp` are each marked "Edition: BlueSpice pro/farm/cloud (deactivated)" with the verbatim note that the extension "is no longer bundled with BlueSpice free." So delegated login is absent from the free edition entirely.
- The `INTERNAL_SIMPLESAMLPHP_*` secrets and the `simplesamlphp/` data scaffold (certs, `saml_idp_metadata.xml`) in the free image are generic image plumbing; the MediaWiki extensions that would consume them are not installed in free, so the scaffolding is inert for SSO.
- `Extension:OAuth` IS present in all editions (auto-creates `oauth_private.key`/`oauth_public.key` under `/data/bluespice/`), but that is MediaWiki acting as an OAuth **provider** for its REST/wire backend — not an OIDC **relying-party** / external-IdP login.
- `Auth_remoteuser` (reverse-proxy header auto-login) is not bundled or referenced in the free image.
- **No-shell config hook exists but is insufficient alone:** the image auto-creates mountable `/data/bluespice/pre-init-settings.php` and `post-init-settings.php` LocalSettings-style override files (documented in the `docker-bluespice-wiki` README), so arbitrary `$wg...` config can be applied without `docker exec` — but SSO config only functions if the extensions are installed, which in free they are not.
- **Custom-image path (not pursued):** the wiki image documents a custom-edition build (`BLUESPICE_URL` build-arg against a custom extension repo), the sanctioned way to add `PluggableAuth` + `OpenIDConnect`. If pursued, PluggableAuth's callback is `Special:PluggableAuthLogin` (→ `https://bluespice.<shard>/wiki/Special:PluggableAuthLogin`, path depends on short-URL config) and scopes default to `openid profile email` — both inferred from MediaWiki-core OpenIDConnect docs, verify against the extension's `extension.json` on build.

### Telemetry opt-out
- No telemetry opt-out env var found. BlueSpice free does not appear to phone home by default; `AI` and `CHAT` service connections are **off by default** (`AI=false`, `CHAT=false`) and only connect to external LLM/chat services when explicitly enabled with provider keys. No action needed beyond leaving those false.

### Shared volume hints
- All persistent data lives under `DATADIR` (`./_volume` by default): `wiki/` (MediaWiki `/data`, shared by installer/web/task), `database/data` + `database/logs`, `search/data`. Map these under `{{ fs.app_data }}/...`. No obvious `{{ fs.shared }}` document-ingest convention — it's a wiki, content lives in the DB; optional `/data/bluespice/content-install` dir triggers one-time content import at install.

### Alternative image candidates considered and rejected
- `bluespice/mediawiki` (2140 pulls) — a plain MediaWiki base image, not the BlueSpice product. Rejected.
- `bluespice/univention-app-image` (1632 pulls) — Univention App Center packaging, not a standalone image. Rejected.
- `docker.bluespice.com/bluespice-pro/wiki`, `.../bluespice-farm/wiki` — pro/farm editions behind a paid private registry login. Rejected (not FOSS, require subscription).
- `bluespice/bluespice-free` (single container, 1.34M pulls) — the most-pulled and simplest, but abandoned at v4.5.2 (2024-09). Not chosen because it ships EOL software.
- Chosen candidate (had integration proceeded): `bluespice/wiki` (32.8k pulls, matches upstream GitHub org `hallowelt`, linked from upstream deploy README, actively tagged to current 5.2.8).

### Deployment quirks / caveats
- Upstream is a shell-launcher + layered compose files (`docker-compose.main.yml`, `.stateless-services.yml`, `.persistent-data-services.yml`, `.proxy.yml`, plus opt-in `.ai/.chat/.clamav/.collabpads/.kerberos/.letsencrypt`). A Freeshard template would flatten the free-edition subset (main + stateless + persistent + replace proxy with shard routing) into one `docker-compose.yml.template`.
- The upstream nginx-proxy container binds 80/443 and mounts `/var/run/docker.sock:ro`; on Freeshard it must be dropped and the entrypoint pointed directly at `wiki-web:9090`, with `WIKI_HOST`/`WIKI_PORT`/`WIKI_PROTOCOL` set to the shard subdomain for correct URL generation.
- First run requires the one-shot `wiki-installer` (`command: start-installer`) to complete (`service_completed_successfully`) before `wiki-web`/`wiki-task` start; it runs DB schema install and takes minutes.
- The wiki image expects specific sibling service hostnames (database, search, cache, pdf, formula, diagram) — renaming containers requires overriding the matching `*_HOST`/`*_PORT` env vars.
- Many `INTERNAL_*` and `WIRE_*` values are passed as Docker *secrets* (file-based) → map to `{{ secret('...') }}`.
- Security advisory BSSA-2026-10 / CVE-2026-114938 is mitigated in-compose via `JAVA_TOOL_OPTIONS` on pdf/diagram and `OPENSEARCH_JAVA_OPTS` on search — carry these over.
- No GPU, no privileged mode needed for the free stack once the nginx-proxy is dropped.

### Long description (for store_info.description_long, if reconsidered)
- "BlueSpice is an enterprise wiki built on MediaWiki, the software behind Wikipedia. It turns the familiar wiki into a structured knowledge platform for teams and organizations, adding a visual editor, document management, page approvals, templates, read confirmations, and quality-management workflows on top of the open MediaWiki core."
- "This is the free, open-source edition (GPL-3.0) from Hallo Welt! GmbH. It runs as a self-contained stack — the wiki application plus its database, search engine, and rendering services for PDF export, formulas and diagrams — so you get a full-featured collaborative knowledge base without any license key or subscription. Paid Pro and Farm editions with additional enterprise features are available separately from the vendor."

### Screenshots
- None extracted within budget. Candidates: https://bluespice.com/products/bluespice-free/ and the BlueSpice Helpdesk.
