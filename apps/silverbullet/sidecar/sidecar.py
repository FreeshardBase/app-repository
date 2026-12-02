#!/usr/bin/env python3
"""SilverBullet owner-provisioning sidecar (long-lived).

SilverBullet 3 never enrolls an unknown OIDC user and never attaches an OIDC
identity to an existing local account: an administrator has to create an SSO
account up front, naming the email the provider will vouch for. The first
sign-in whose verified email matches then binds that account to the
provider's subject for good.

This sidecar is that administrator. Each reconcile pass, in order:

1. Sign in to SilverBullet's Dashboard as ``freeshard-system``, the local admin
   the compose template's seed job created with ``silverbullet setup``. The
   session cookie is kept across passes and renewed only when it stops working.
2. Read the owner's verified email from core's ``/internal/owner``.
3. Reconcile the owner's SSO admin account (``OWNER_USERNAME``) against it:
     - absent: create it with that expected email;
     - unbound and expecting another email (the owner's verified email changed
       before their first sign-in): delete and recreate it, since SilverBullet
       has no endpoint to change an enrollment's email;
     - bound to a sign-in, or already expecting that email: nothing to do.

Every step is GET-compare-write against SilverBullet's admin API under
``/.dashboard/api/admin``: a pass that finds nothing to change is a clean pass,
so repeating it is safe. stdlib only, per the sidecar contract.
"""
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
log = logging.getLogger("silverbullet-sidecar")

SILVERBULLET_URL = os.environ.get("SILVERBULLET_URL", "http://silverbullet:3000").rstrip("/")
# shard_core is the core container's name on the shared `portal` network.
CORE_URL = os.environ.get("CORE_URL", "http://shard_core").rstrip("/")
SYSTEM_USERNAME = os.environ.get("SYSTEM_USERNAME", "freeshard-system")
SYSTEM_PASSWORD = os.environ.get("SYSTEM_PASSWORD", "")
# Must equal the providerId the seed job writes into authentication.json.
PROVIDER_ID = os.environ.get("PROVIDER_ID", "")
OWNER_USERNAME = os.environ.get("OWNER_USERNAME", "owner")
POLL_INTERVAL_SECONDS = int(os.environ.get("POLL_INTERVAL_SECONDS", "300"))
HTTP_TIMEOUT = 10

ADMIN_API = f"{SILVERBULLET_URL}/.dashboard/api/admin"


def _api(method: str, url: str, cookie: str | None = None, payload: dict | None = None):
    """Call a JSON endpoint.

    Returns ``(status_code, parsed_body_or_None, set_cookie_header_or_None)``.
    An HTTP error status (401, 404, ...) is returned, not raised, so callers
    can branch on it; a JSON error body is parsed and returned too so a caller
    can surface SilverBullet's reason. A transport failure (host unreachable,
    timeout) raises ``URLError``/``OSError`` for the pass to treat as
    transient. A 2xx body that is not JSON raises ``RuntimeError``.
    """
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Accept": "application/json"}
    if cookie is not None:
        headers["Cookie"] = cookie
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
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


def reconcile(session: Session) -> None:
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


def main() -> int:
    if not SYSTEM_PASSWORD or not PROVIDER_ID:
        log.error("SYSTEM_PASSWORD and PROVIDER_ID must be set; refusing to run")
        return 1
    session = Session()
    while True:
        try:
            reconcile(session)
        except (urllib.error.URLError, OSError) as exc:
            log.error("silverbullet or core unreachable this pass: %s", exc)
        except RuntimeError as exc:
            log.error("reconcile pass failed: %s", exc)
        time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    sys.exit(main())
