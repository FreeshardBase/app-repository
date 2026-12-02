#!/usr/bin/env python3
"""SilverBullet provisioning sidecar (long-lived).

Brings a fresh SilverBullet 3 data folder up to a shard-ready state and keeps
the shard owner's account in step with core. Each reconcile pass, in order:

1. **Sign-in provider.** Write ``authentication.json`` (SilverBullet's active
   OIDC provider) into the data folder from the shard's OIDC client, only when
   the file on disk differs. This is the one thing done as a file rather than
   through SilverBullet's API: the Dashboard only activates a provider after an
   interactive browser sign-in test, so there is no unattended API path.
   SilverBullet refuses to boot on an invalid ``authentication.json``, so every
   value is validated first and an unusable OIDC client (e.g. a dev shard's
   ``http://`` issuer) leaves the file alone.
2. **First admin.** An empty data folder boots SilverBullet into setup mode.
   When it is there, complete setup through its own setup API with a
   ``freeshard-system`` local admin and a space at ``/``. On completion
   SilverBullet hot-swaps into its multi-space stack without a restart and
   reads ``authentication.json`` at that moment, which is why step 1 comes
   first. Outside setup mode SilverBullet only reads ``authentication.json``
   at start, so a later rewrite takes effect at its next start.
3. **Owner account.** SilverBullet 3 never enrolls an unknown OIDC user and
   never attaches an OIDC identity to an existing local account: an admin has
   to create an SSO account up front, naming the email the provider will vouch
   for. Signed in as ``freeshard-system``, reconcile the owner's SSO admin
   account (``OWNER_USERNAME``) against core's ``/internal/owner``:
     - absent: create it with the owner's verified email;
     - unbound and expecting another email (the owner's verified email changed
       before their first sign-in): delete and recreate it, since SilverBullet
       has no endpoint to change an enrollment's email;
     - bound to a sign-in, or already expecting that email: nothing to do.

Every step compares before it writes, so a pass that finds nothing to change
is a clean pass and repeating it is safe. stdlib only, per the sidecar
contract.
"""
import json
import logging
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("silverbullet-sidecar")

SILVERBULLET_URL = os.environ.get("SILVERBULLET_URL", "http://silverbullet:3000").rstrip("/")
# shard_core is the core container's name on the shared `portal` network.
CORE_URL = os.environ.get("CORE_URL", "http://shard_core").rstrip("/")
# SilverBullet's data folder, mounted into this container.
DATA_DIR = os.environ.get("DATA_DIR", "/data")
SYSTEM_USERNAME = os.environ.get("SYSTEM_USERNAME", "freeshard-system")
SYSTEM_PASSWORD = os.environ.get("SYSTEM_PASSWORD", "")
SPACE_NAME = os.environ.get("SPACE_NAME", "Notes")
PROVIDER_ID = os.environ.get("PROVIDER_ID", "")
OIDC_ISSUER = os.environ.get("OIDC_ISSUER", "")
OIDC_CLIENT_ID = os.environ.get("OIDC_CLIENT_ID", "")
OIDC_CLIENT_SECRET = os.environ.get("OIDC_CLIENT_SECRET", "")
CENTRAL_ORIGIN = os.environ.get("CENTRAL_ORIGIN", "")
BUTTON_LABEL = os.environ.get("BUTTON_LABEL", "Login with Shard")
OWNER_USERNAME = os.environ.get("OWNER_USERNAME", "owner")
POLL_INTERVAL_SECONDS = int(os.environ.get("POLL_INTERVAL_SECONDS", "300"))
HTTP_TIMEOUT = 10
# How long to wait for SilverBullet to swap from setup mode into its
# multi-space stack after setup completes (it took well under a second locally).
SETUP_SWAP_TIMEOUT_SECONDS = 15

AUTH_FILE = "authentication.json"
# Its presence is SilverBullet's own "this folder is configured" test
# (server/src/multi/setup.rs, is_configured).
USERS_FILE = "users.json"
ADMIN_API = f"{SILVERBULLET_URL}/.dashboard/api/admin"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface a redirect as its own status instead of following it.

    Outside setup mode SilverBullet answers ``/.setup/api/status`` with a 302
    to its sign-in page; that 302 is the answer, not something to chase.
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _api(method: str, url: str, cookie: str | None = None, payload: dict | None = None):
    """Call a JSON endpoint.

    Returns ``(status_code, parsed_body_or_None, set_cookie_header_or_None)``.
    An HTTP error or redirect status (302, 401, 404, ...) is returned, not
    raised, so callers can branch on it; a JSON error body is parsed and
    returned too so a caller can surface SilverBullet's reason. A transport
    failure (host unreachable, timeout) raises ``URLError``/``OSError`` for the
    pass to treat as transient. A 2xx body that is not JSON raises
    ``RuntimeError``.
    """
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json"}
    if cookie is not None:
        headers["Cookie"] = cookie
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with _opener.open(req, timeout=HTTP_TIMEOUT) as resp:
            raw = resp.read()
            try:
                body = json.loads(raw) if raw else None
            except json.JSONDecodeError as exc:
                raise RuntimeError(f"non-JSON response from {url}: {exc}") from exc
            return resp.status, body, resp.headers.get("Set-Cookie")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            body = json.loads(raw) if raw else None
        except json.JSONDecodeError:
            body = None
        return exc.code, body, None


def _reason(body) -> str:
    """SilverBullet's error message from an ``{"errors": [...]}`` body."""
    if isinstance(body, dict):
        errors = body.get("errors") or []
        if errors and isinstance(errors[0], dict):
            return errors[0].get("message") or ""
        return body.get("error") or ""
    return ""


def normalize_email(email: str) -> str:
    """SilverBullet's own normalization: trim, lowercase only the domain."""
    local, _, domain = email.strip().partition("@")
    return f"{local}@{domain.lower()}"


# --- 1. authentication.json ----------------------------------------------------


def _https_url_problem(value: str, origin_only: bool) -> str | None:
    """Why ``value`` would make SilverBullet refuse to boot, or None if it won't.

    Mirrors SilverBullet's ``validated_url`` (server/src/auth/oidc/config.rs):
    HTTPS with a host and no credentials, query or fragment; for the central
    origin, also no path. Stricter where that is cheap (no whitespace, a valid
    port), since a value SilverBullet rejects stops it from starting at all.
    """
    if not value or any(c.isspace() for c in value) or "?" in value or "#" in value:
        return "empty, or contains whitespace, a query or a fragment"
    try:
        parts = urllib.parse.urlsplit(value)
        parts.port  # raises ValueError on a malformed port
    except ValueError:
        return "not a valid URL"
    if parts.scheme != "https":
        return "not https"
    if not parts.hostname or parts.username is not None or parts.password is not None:
        return "no host, or carries credentials"
    if origin_only and parts.path not in ("", "/"):
        return "has a path"
    return None


def desired_auth_settings() -> tuple[dict | None, str]:
    """The authentication.json SilverBullet should run with, or why there is none.

    The shape is SilverBullet's internal provider store, pinned to 3.0.1:
    ``Settings`` (revision/enabled/active/draft/testedRevision) in
    server/src/auth/oidc/store.rs and the camelCase ``ProviderConfig`` fields
    in server/src/auth/oidc/config.rs. Verify both on every version bump.
    """
    problems = []
    for name, value, origin_only in (
        ("OIDC_ISSUER", OIDC_ISSUER, False),
        ("CENTRAL_ORIGIN", CENTRAL_ORIGIN, True),
    ):
        problem = _https_url_problem(value, origin_only)
        if problem:
            problems.append(f"{name} {problem}")
    for name, value in (
        ("OIDC_CLIENT_ID", OIDC_CLIENT_ID),
        ("OIDC_CLIENT_SECRET", OIDC_CLIENT_SECRET),
        ("PROVIDER_ID", PROVIDER_ID),
    ):
        if not value.strip():
            problems.append(f"{name} is empty")
    if not BUTTON_LABEL.strip() or len(BUTTON_LABEL) > 100:
        problems.append("BUTTON_LABEL is empty or longer than 100 characters")
    if problems:
        return None, "; ".join(problems)
    return {
        "revision": 1,
        "enabled": True,
        "active": {
            "providerId": PROVIDER_ID,
            "issuer": OIDC_ISSUER,
            "centralOrigin": CENTRAL_ORIGIN,
            "clientId": OIDC_CLIENT_ID,
            "clientSecret": OIDC_CLIENT_SECRET,
            "workspaceDomain": "",
            "buttonLabel": BUTTON_LABEL,
        },
        "draft": None,
        "testedRevision": None,
    }, ""


def _auth_path() -> str:
    return os.path.join(DATA_DIR, AUTH_FILE)


def _is_configured() -> bool:
    return os.path.exists(os.path.join(DATA_DIR, USERS_FILE))


def _read_auth_file():
    """The parsed file, or None when it is missing or not valid JSON."""
    try:
        with open(_auth_path(), "rb") as f:
            return json.load(f)
    except FileNotFoundError:
        return None
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def _write_auth_file(settings: dict) -> None:
    """Atomically replace authentication.json, mode 600, owned like the folder.

    SilverBullet's entrypoint drops privileges to the data folder's owner, so
    the file must belong to that uid:gid for the server to read it.
    """
    folder = os.stat(DATA_DIR)
    fd, tmp = tempfile.mkstemp(prefix=".authentication.json.", dir=DATA_DIR)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(settings, f, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.chown(tmp, folder.st_uid, folder.st_gid)
        os.replace(tmp, _auth_path())
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def _remove_auth_file() -> None:
    try:
        os.unlink(_auth_path())
    except FileNotFoundError:
        pass


def sync_auth_file(setup_mode: bool) -> None:
    """Step 1: bring authentication.json in line with the shard's OIDC client."""
    desired, problem = desired_auth_settings()
    if desired is None:
        log.error("shard OIDC client unusable (%s); leaving %s unchanged, Login with Shard stays off",
                  problem, AUTH_FILE)
        return

    if not setup_mode and not _is_configured():
        # SilverBullet boots a folder that has files but no spaces.json into
        # its legacy-migration flow (bin/silverbullet/src/boot.rs, detect), so
        # an authentication.json alone in an unconfigured folder turns the
        # next start into a migration wizard. Only write it right before
        # setup completes; see complete_setup for the rollback.
        _clear_stranded_auth_file()
        return

    if _read_auth_file() == desired:
        log.info("%s already matches the shard's OIDC client", AUTH_FILE)
        return
    _write_auth_file(desired)
    if setup_mode:
        log.info("wrote %s for the shard's OIDC client", AUTH_FILE)
    else:
        log.info("wrote %s for the shard's OIDC client; SilverBullet reads it at its next start",
                 AUTH_FILE)


def _clear_stranded_auth_file() -> None:
    """SilverBullet is neither configured nor in setup mode.

    That is the migration flow, which is what an earlier pass's
    authentication.json causes if SilverBullet restarted before setup
    completed. If that file is all the folder holds, removing it lets the next
    start boot into setup mode again. Anything else in the folder is not ours
    to touch.
    """
    entries = [e for e in os.listdir(DATA_DIR) if not e.startswith(".")]
    if entries == [AUTH_FILE]:
        _remove_auth_file()
        raise RuntimeError(
            f"SilverBullet is in its migration flow because {AUTH_FILE} was the only file in an "
            f"unconfigured data folder; removed it, setup completes after SilverBullet's next start"
        )
    raise RuntimeError(
        f"SilverBullet is neither set up nor in setup mode (data folder holds {sorted(entries)}); "
        f"not provisioning"
    )


# --- 2. first admin ------------------------------------------------------------


def in_setup_mode() -> bool:
    """Whether SilverBullet is serving its unauthenticated setup surface.

    In setup mode ``/.setup/api/status`` answers 200 with ``{"root": ...}``
    (server/src/multi/setup_api.rs, handle_status). Once set up, the path is
    behind sign-in and answers with a redirect or 401 instead.
    """
    status, body, _ = _api("GET", f"{SILVERBULLET_URL}/.setup/api/status")
    return status == 200 and isinstance(body, dict) and "root" in body


def complete_setup() -> None:
    """Step 2: create the ``freeshard-system`` admin and a space at ``/``.

    Body shape: ``SetupRequest``/``FirstSpace`` in server/src/multi/setup.rs.
    The same request ``silverbullet setup <folder> --admin u:p --space Notes
    --at /`` builds.
    """
    payload = {
        "adminUsername": SYSTEM_USERNAME,
        "adminPassword": SYSTEM_PASSWORD,
        "space": {"name": SPACE_NAME, "prefix": "/"},
    }
    status, body, _ = _api("POST", f"{SILVERBULLET_URL}/.setup/api/complete", payload=payload)
    if status != 200:
        if not _is_configured():
            # Leave no authentication.json behind in a folder that is still
            # unconfigured: it would send SilverBullet's next start into the
            # migration flow. The next pass writes it again before retrying.
            _remove_auth_file()
        raise RuntimeError(f"POST /.setup/api/complete returned HTTP {status}: {_reason(body)}")

    # SilverBullet answers before it has swapped in its multi-space stack.
    deadline = time.monotonic() + SETUP_SWAP_TIMEOUT_SECONDS
    while in_setup_mode():
        if time.monotonic() > deadline:
            raise RuntimeError("setup completed but SilverBullet is still serving its setup surface")
        time.sleep(0.5)
    log.info("completed SilverBullet setup with admin %s and space '%s' at /", SYSTEM_USERNAME, SPACE_NAME)


# --- 3. owner account ----------------------------------------------------------


class Session:
    """The ``freeshard-system`` Dashboard session, reused across passes.

    Signing in once per sidecar lifetime, not once per pass, keeps
    SilverBullet's browser-session store from filling with one session every
    poll interval.
    """

    def __init__(self):
        self.cookie: str | None = None

    def _login(self) -> str:
        payload = {"username": SYSTEM_USERNAME, "password": SYSTEM_PASSWORD}
        status, body, set_cookie = _api("POST", f"{SILVERBULLET_URL}/.dashboard/api/login", payload=payload)
        if status != 200 or not isinstance(body, dict) or body.get("status") != "ok" or not set_cookie:
            raise RuntimeError(f"sign-in as {SYSTEM_USERNAME} rejected (HTTP {status}): {_reason(body)}")
        # "auth_<host>=<jwt>; Path=/; HttpOnly; ..." -> "auth_<host>=<jwt>"
        return set_cookie.split(";", 1)[0]

    def call(self, method: str, path: str, payload: dict | None = None):
        """Admin API call, signing in first or again when the session is gone."""
        if self.cookie is None:
            self.cookie = self._login()
        status, body, _ = _api(method, f"{ADMIN_API}{path}", self.cookie, payload)
        if status == 401:
            self.cookie = self._login()
            status, body, _ = _api(method, f"{ADMIN_API}{path}", self.cookie, payload)
        return status, body


def _fetch_owner_email() -> str | None:
    """Return the owner's verified email, or None when there is none yet."""
    status, body, _ = _api("GET", f"{CORE_URL}/internal/owner")
    if status == 404:
        return None
    if status != 200 or not isinstance(body, dict):
        raise RuntimeError(f"GET /internal/owner returned HTTP {status}")
    return body.get("email") or None


def _owner_path() -> str:
    return f"/users/{urllib.parse.quote(OWNER_USERNAME, safe='')}"


def _create_owner(session: Session, email: str) -> None:
    payload = {
        "username": OWNER_USERNAME,
        "loginMethod": "sso",
        "providerId": PROVIDER_ID,
        "expectedEmail": email,
        "admin": True,
        "email": email,
    }
    status, body = session.call("POST", "/users", payload)
    if status != 200:
        raise RuntimeError(f"POST /users for {OWNER_USERNAME} returned HTTP {status}: {_reason(body)}")


def reconcile_owner(session: Session) -> None:
    owner_email = _fetch_owner_email()
    if not owner_email:
        log.info("owner has no verified email yet; not provisioning an SSO account")
        return

    status, account = session.call("GET", _owner_path())
    if status == 404:
        _create_owner(session, owner_email)
        log.info("created SSO admin account %s for the owner's verified email", OWNER_USERNAME)
        return
    if status != 200 or not isinstance(account, dict):
        raise RuntimeError(f"GET {_owner_path()} returned HTTP {status}: {_reason(account)}")

    sso = account.get("sso")
    if account.get("loginMethod") != "sso" or not isinstance(sso, dict):
        raise RuntimeError(
            f"{OWNER_USERNAME} exists as a local-password account; not converting it to SSO"
        )
    if sso.get("identity"):
        log.info("%s is bound to its sign-in already; nothing to do", OWNER_USERNAME)
        return
    if (
        sso.get("providerId") == PROVIDER_ID
        and normalize_email(sso.get("expectedEmail") or "") == normalize_email(owner_email)
    ):
        log.info("%s already expects the owner's verified email; nothing to do", OWNER_USERNAME)
        return

    # Unbound and stale: never signed in, so it holds no sessions or tokens.
    status, body = session.call("DELETE", _owner_path())
    if status != 200:
        raise RuntimeError(f"DELETE {_owner_path()} returned HTTP {status}: {_reason(body)}")
    _create_owner(session, owner_email)
    log.info("re-enrolled unbound SSO account %s for the owner's current verified email", OWNER_USERNAME)


# --- the pass ------------------------------------------------------------------


def reconcile(session: Session) -> None:
    setup_mode = in_setup_mode()
    sync_auth_file(setup_mode)
    if setup_mode:
        complete_setup()
    reconcile_owner(session)


def main() -> int:
    if not SYSTEM_PASSWORD or not PROVIDER_ID:
        log.error("SYSTEM_PASSWORD and PROVIDER_ID must be set; refusing to run")
        return 1
    session = Session()
    while True:
        try:
            reconcile(session)
        except (urllib.error.URLError, OSError) as exc:
            log.error("silverbullet, core or the data folder unreachable this pass: %s", exc)
        except RuntimeError as exc:
            log.error("reconcile pass failed: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
