"""Tests for the SilverBullet provisioning sidecar.

Run: python3 -m unittest -v (from this directory).

The long-lived mode's tests drive reconcile() against a fake that models
SilverBullet 3.0.1's setup API, Dashboard login and admin users API (status
codes and body shapes as observed against the real server) plus core's owner
endpoint; the init mode's tests call main(["init"]). A temp directory stands
in for the data folder, and each test asserts the side effects a real run
would produce.
"""
import json
import os
import shutil
import stat
import tempfile
import unittest
import urllib.parse
from unittest import mock

import sidecar

PROVIDER = "3495addc-c58b-4245-89ac-ca34a083f327"
SYSTEM_PW = "syssecret"
OIDC = {
    "OIDC_ISSUER": "https://abc123.freeshard.cloud/core/public/oidc",
    "OIDC_CLIENT_ID": "cid_8f3kq2",
    "OIDC_CLIENT_SECRET": "sec_Zx81mQ",
    "CENTRAL_ORIGIN": "https://silverbullet.abc123.freeshard.cloud",
    "BUTTON_LABEL": "Login with Shard",
}


def read_json(path):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def expected_auth(**overrides):
    active = {
        "providerId": PROVIDER,
        "issuer": OIDC["OIDC_ISSUER"],
        "centralOrigin": OIDC["CENTRAL_ORIGIN"],
        "clientId": OIDC["OIDC_CLIENT_ID"],
        "clientSecret": OIDC["OIDC_CLIENT_SECRET"],
        "workspaceDomain": "",
        "buttonLabel": "Login with Shard",
    }
    active.update(overrides)
    return {"revision": 1, "enabled": True, "active": active, "draft": None, "testedRevision": None}


class FakeSilverBullet:
    """Minimal model of SilverBullet's /.setup/api + /.dashboard/api + core's /internal/owner."""

    def __init__(self, owner_email, owner_status=200, users=None, data_dir=None,
                 setup_mode=False, complete_status=200, stays_in_setup=False):
        self.owner_email = owner_email
        self.owner_status = owner_status
        self.data_dir = data_dir
        self.setup_mode = setup_mode
        self.complete_status = complete_status
        self.stays_in_setup = stays_in_setup
        # authentication.json as it was on disk when setup completed
        self.auth_at_complete = "not called"
        # username -> user JSON as GET /users/{name} returns it
        self.users = users or {}
        self.sessions = set()
        self.logins = 0
        self.calls = []

    def expire_sessions(self):
        self.sessions.clear()

    def api(self, method, url, cookie=None, payload=None):
        self.calls.append((method, url, payload))
        if url.endswith("/internal/owner"):
            if self.owner_status != 200:
                return self.owner_status, None, None
            return 200, {"id": 1, "username": "max", "display_name": "Max",
                         "email": self.owner_email}, None

        if url.endswith("/.setup/api/status"):
            if self.setup_mode:
                return 200, {"root": "/data"}, None
            return 302, None, None

        if url.endswith("/.setup/api/complete"):
            if not self.setup_mode:
                return 302, None, None
            path = os.path.join(self.data_dir, "authentication.json")
            self.auth_at_complete = read_json(path)
            if self.complete_status != 200:
                return self.complete_status, {"errors": [{"field": "", "message": "boom"}]}, None
            if payload != {"adminUsername": "freeshard-system", "adminPassword": SYSTEM_PW,
                           "space": {"name": "Notes", "prefix": "/"}}:
                return 400, {"errors": [{"field": "", "message": f"unexpected {payload!r}"}]}, None
            with open(os.path.join(self.data_dir, "users.json"), "w") as f:
                f.write("{}")
            self.setup_mode = self.stays_in_setup
            return 200, {"status": "ok"}, None

        if url.endswith("/.dashboard/api/login"):
            if payload == {"username": "freeshard-system", "password": SYSTEM_PW}:
                self.logins += 1
                token = f"jwt{self.logins}"
                self.sessions.add(token)
                return 200, {"status": "ok"}, f"auth_silverbullet_3000={token}; Path=/; HttpOnly; SameSite=Lax"
            return 200, {"status": "error", "error": "Invalid username and/or password"}, None

        if cookie is None or cookie.split("=", 1)[1] not in self.sessions:
            return 401, None, None

        path = url.split("/.dashboard/api/admin", 1)[1]
        if path.startswith("/users/"):
            name = urllib.parse.unquote(path[len("/users/"):])
            if name not in self.users:
                return 404, {"errors": [{"field": "", "message": f"no such user {name!r}"}]}, None
            if method == "GET":
                return 200, dict(self.users[name]), None
            if method == "DELETE":
                del self.users[name]
                return 200, {"status": "ok"}, None

        if path == "/users" and method == "POST":
            name = payload["username"]
            if name in self.users:
                return 400, {"errors": [{"field": "username", "message": f"user {name!r} already exists"}]}, None
            want = sidecar.normalize_email(payload["expectedEmail"])
            for user in self.users.values():
                sso = user.get("sso") or {}
                if sso.get("providerId") == payload["providerId"] and sso.get("expectedEmail") == want:
                    return 400, {"errors": [{"field": "expectedEmail", "message": "SSO enrollment already exists"}]}, None
            self.users[name] = {
                "admin": payload["admin"], "disabled": False, "loginMethod": "sso",
                "email": payload.get("email"),
                "sso": {"providerId": payload["providerId"], "expectedEmail": want},
                "tokens": {},
            }
            return 200, {"status": "ok"}, None

        return 404, None, None


def sso_user(email, identity=None, provider=PROVIDER):
    sso = {"providerId": provider, "expectedEmail": email}
    if identity:
        sso["identity"] = identity
    return {"admin": True, "disabled": False, "loginMethod": "sso", "sso": sso, "tokens": {}}


class SidecarTestCase(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data)
        for name, value in {"SYSTEM_PASSWORD": SYSTEM_PW, "PROVIDER_ID": PROVIDER,
                            "OWNER_USERNAME": "owner", "SPACE_NAME": "Notes",
                            "DATA_DIR": self.data, **OIDC}.items():
            self.patch(name, value)
        # A configured folder unless a test says otherwise.
        self.put("users.json", "{}")

    def patch(self, name, value):
        original = getattr(sidecar, name)
        self.addCleanup(setattr, sidecar, name, original)
        setattr(sidecar, name, value)

    def put(self, name, content):
        with open(os.path.join(self.data, name), "w") as f:
            f.write(content)

    def auth_file(self):
        return read_json(os.path.join(self.data, "authentication.json"))

    def auth_bytes(self):
        path = os.path.join(self.data, "authentication.json")
        if not os.path.exists(path):
            return None
        with open(path, "rb") as f:
            return f.read()

    def run_pass(self, backend, session=None):
        backend.data_dir = self.data
        self.patch("_api", backend.api)
        session = session or sidecar.Session()
        sidecar.reconcile(session)
        return session

    def writes(self, backend):
        return [c for c in backend.calls if c[0] in ("POST", "DELETE") and "/admin/" in c[1]]


class ReconcileTest(SidecarTestCase):
    def test_fresh_install_creates_owner_as_sso_admin(self):
        backend = FakeSilverBullet(owner_email="Max@Example.COM")
        self.run_pass(backend)
        owner = backend.users["owner"]
        self.assertTrue(owner["admin"])
        self.assertEqual(owner["sso"], {"providerId": PROVIDER, "expectedEmail": "Max@example.com"})

    def test_converged_account_is_left_alone(self):
        backend = FakeSilverBullet(owner_email="max@example.com",
                                   users={"owner": sso_user("max@example.com")})
        self.run_pass(backend)
        self.assertEqual(self.writes(backend), [])

    def test_domain_case_difference_counts_as_converged(self):
        backend = FakeSilverBullet(owner_email="max@EXAMPLE.com",
                                   users={"owner": sso_user("max@example.com")})
        self.run_pass(backend)
        self.assertEqual(self.writes(backend), [])

    def test_unbound_account_with_stale_email_is_reenrolled(self):
        backend = FakeSilverBullet(owner_email="new@example.com",
                                   users={"owner": sso_user("old@example.com")})
        self.run_pass(backend)
        self.assertEqual(backend.users["owner"]["sso"]["expectedEmail"], "new@example.com")
        self.assertEqual([c[0] for c in self.writes(backend)], ["DELETE", "POST"])

    def test_bound_account_is_never_touched_even_if_email_changed(self):
        identity = {"issuer": "https://shard/core/public/oidc", "subject": "1"}
        backend = FakeSilverBullet(owner_email="new@example.com",
                                   users={"owner": sso_user("old@example.com", identity)})
        self.run_pass(backend)
        self.assertEqual(self.writes(backend), [])
        self.assertEqual(backend.users["owner"]["sso"]["identity"], identity)

    def test_no_verified_email_provisions_nothing(self):
        backend = FakeSilverBullet(owner_email=None)
        self.run_pass(backend)
        self.assertEqual(backend.users, {})
        self.assertEqual(backend.logins, 0, "no sign-in needed when there is nothing to do")

    def test_owner_not_provisioned_in_core_provisions_nothing(self):
        backend = FakeSilverBullet(owner_email=None, owner_status=404)
        self.run_pass(backend)
        self.assertEqual(backend.users, {})

    def test_core_error_is_a_failure(self):
        backend = FakeSilverBullet(owner_email="max@example.com", owner_status=500)
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)

    def test_local_account_with_owner_name_is_not_converted(self):
        local = {"admin": True, "disabled": False, "loginMethod": "local", "sso": None, "tokens": {}}
        backend = FakeSilverBullet(owner_email="max@example.com", users={"owner": local})
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(backend.users["owner"], local)
        self.assertEqual(self.writes(backend), [])

    def test_wrong_system_password_is_a_failure(self):
        self.patch("SYSTEM_PASSWORD", "wrong")
        backend = FakeSilverBullet(owner_email="max@example.com")
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(backend.users, {})

    def test_session_is_reused_across_passes(self):
        backend = FakeSilverBullet(owner_email="max@example.com")
        session = self.run_pass(backend)
        self.run_pass(backend, session)
        self.run_pass(backend, session)
        self.assertEqual(backend.logins, 1)

    def test_expired_session_signs_in_again(self):
        backend = FakeSilverBullet(owner_email="max@example.com")
        session = self.run_pass(backend)
        backend.expire_sessions()
        backend.owner_email = "new@example.com"
        self.run_pass(backend, session)
        self.assertEqual(backend.logins, 2)
        self.assertEqual(backend.users["owner"]["sso"]["expectedEmail"], "new@example.com")


class InitTest(SidecarTestCase):
    """The init mode, run before SilverBullet starts."""

    def run_init(self):
        self.assertEqual(sidecar.main(["init"]), 0)

    def test_written_when_missing(self):
        with self.assertLogs("silverbullet-sidecar", "INFO") as logs:
            self.run_init()
        self.assertEqual(self.auth_file(), expected_auth())
        mode = os.stat(os.path.join(self.data, "authentication.json")).st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)
        self.assertTrue(any("wrote authentication.json" in line for line in logs.output), logs.output)
        # No temp file left behind.
        self.assertEqual(sorted(os.listdir(self.data)), ["authentication.json", "users.json"])

    def test_untouched_when_equal(self):
        # Same content, different formatting: compared as JSON, not as bytes.
        original = json.dumps(expected_auth(), separators=(",", ":")).encode()
        self.put("authentication.json", original.decode())
        self.run_init()
        self.assertEqual(self.auth_bytes(), original)

    def test_stale_client_from_a_previous_install_is_replaced(self):
        # Uninstall deletes the shard's OIDC client, the data folder survives,
        # reinstall registers a new client_id.
        self.put("authentication.json", json.dumps(expected_auth(clientId="cid_deleted", clientSecret="old")))
        self.run_init()
        self.assertEqual(self.auth_file(), expected_auth())

    def test_rewritten_when_corrupt(self):
        self.put("authentication.json", "{not json")
        self.run_init()
        self.assertEqual(self.auth_file(), expected_auth())

    def test_fresh_folder_is_left_empty(self):
        # authentication.json alone would boot SilverBullet into its
        # legacy-migration flow instead of setup mode.
        os.unlink(os.path.join(self.data, "users.json"))
        self.run_init()
        self.assertEqual(os.listdir(self.data), [])

    def test_missing_data_folder_exits_0(self):
        self.patch("DATA_DIR", os.path.join(self.data, "absent"))
        self.run_init()
        self.assertFalse(os.path.exists(os.path.join(self.data, "absent")))

    def test_unusable_oidc_values_exit_0_and_never_write(self):
        cases = {
            "http issuer (disable_ssl dev shard)": {"OIDC_ISSUER": "http://abc123.freeshard.cloud/core/public/oidc"},
            "empty issuer": {"OIDC_ISSUER": ""},
            "issuer with query": {"OIDC_ISSUER": "https://abc123.freeshard.cloud/oidc?x=1"},
            "issuer with fragment": {"OIDC_ISSUER": "https://abc123.freeshard.cloud/oidc#x"},
            "issuer with credentials": {"OIDC_ISSUER": "https://u:p@abc123.freeshard.cloud/oidc"},
            "issuer with bad port": {"OIDC_ISSUER": "https://abc123.freeshard.cloud:99999/oidc"},
            "http central origin": {"CENTRAL_ORIGIN": "http://silverbullet.abc123.freeshard.cloud"},
            "central origin with path": {"CENTRAL_ORIGIN": "https://silverbullet.abc123.freeshard.cloud/x"},
            "empty client id": {"OIDC_CLIENT_ID": ""},
            "blank client secret": {"OIDC_CLIENT_SECRET": "  "},
            "empty provider id": {"PROVIDER_ID": ""},
            "empty button label": {"BUTTON_LABEL": ""},
        }
        existing = json.dumps(expected_auth(clientSecret="previous"))
        for label, overrides in cases.items():
            for start in (None, existing):
                with self.subTest(label, existing_file=start is not None):
                    path = os.path.join(self.data, "authentication.json")
                    if start is None:
                        if os.path.exists(path):
                            os.unlink(path)
                    else:
                        self.put("authentication.json", start)
                    for name, value in overrides.items():
                        self.patch(name, value)
                    with self.assertLogs("silverbullet-sidecar", "ERROR"):
                        self.run_init()
                    self.assertEqual(self.auth_bytes(), None if start is None else start.encode())
                    for name in overrides:
                        self.patch(name, OIDC.get(name, PROVIDER))

    def test_write_failure_exits_0_and_leaves_the_file(self):
        stale = json.dumps(expected_auth(clientId="cid_deleted"))
        self.put("authentication.json", stale)
        refuse = mock.patch.object(sidecar.os, "chown", side_effect=PermissionError("chown refused"))
        with refuse, self.assertLogs("silverbullet-sidecar", "ERROR") as logs:
            self.run_init()
        self.assertTrue(any("chown refused" in line for line in logs.output), logs.output)
        self.assertEqual(self.auth_bytes(), stale.encode())
        self.assertEqual(sorted(os.listdir(self.data)), ["authentication.json", "users.json"])

    def test_unexpected_error_exits_0(self):
        def boom():
            raise ValueError("unexpected")

        self.patch("desired_auth_settings", boom)
        with self.assertLogs("silverbullet-sidecar", "ERROR"):
            self.run_init()

    def test_https_central_origin_with_trailing_slash_is_accepted(self):
        self.patch("CENTRAL_ORIGIN", OIDC["CENTRAL_ORIGIN"] + "/")
        self.run_init()
        self.assertEqual(self.auth_file(), expected_auth(centralOrigin=OIDC["CENTRAL_ORIGIN"] + "/"))

    def test_init_needs_no_system_password(self):
        self.patch("SYSTEM_PASSWORD", "")
        self.run_init()
        self.assertEqual(self.auth_file(), expected_auth())

    def test_unknown_mode_is_refused(self):
        with self.assertLogs("silverbullet-sidecar", "ERROR"):
            self.assertEqual(sidecar.main(["bogus"]), 1)


class NormalModeAuthFileTest(SidecarTestCase):
    """The long-lived mode in a configured folder, SilverBullet running normally."""

    def test_stale_auth_file_is_not_rewritten(self):
        # SilverBullet would not reread it until its next start; the init
        # mode owns that.
        stale = json.dumps(expected_auth(clientId="cid_deleted"))
        self.put("authentication.json", stale)
        self.run_pass(FakeSilverBullet(owner_email="max@example.com"))
        self.assertEqual(self.auth_bytes(), stale.encode())

    def test_missing_auth_file_is_not_written(self):
        self.run_pass(FakeSilverBullet(owner_email="max@example.com"))
        self.assertIsNone(self.auth_bytes())


class SetupTest(SidecarTestCase):
    """Step 1: a fresh data folder, SilverBullet in setup mode."""

    def setUp(self):
        super().setUp()
        os.unlink(os.path.join(self.data, "users.json"))

    def test_setup_completes_after_the_auth_file_is_written(self):
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=True)
        self.run_pass(backend)
        # SilverBullet saw the finished file at the moment setup completed.
        self.assertEqual(backend.auth_at_complete, expected_auth())
        urls = [c[1].split(":3000", 1)[-1] for c in backend.calls]
        self.assertLess(urls.index("/.setup/api/complete"), urls.index("/.dashboard/api/login"))
        self.assertFalse(backend.setup_mode)
        self.assertEqual(backend.users["owner"]["sso"]["expectedEmail"], "max@example.com")

    def test_setup_not_called_outside_setup_mode(self):
        self.put("users.json", "{}")
        backend = FakeSilverBullet(owner_email="max@example.com")
        self.run_pass(backend)
        self.assertEqual(backend.auth_at_complete, "not called")
        self.assertNotIn("/.setup/api/complete", " ".join(c[1] for c in backend.calls))

    def test_setup_completes_without_an_auth_file_when_oidc_unusable(self):
        self.patch("OIDC_ISSUER", "http://abc123.freeshard.cloud/core/public/oidc")
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=True)
        self.run_pass(backend)
        self.assertIsNone(backend.auth_at_complete)
        self.assertIsNone(self.auth_file())
        self.assertIn("owner", backend.users)

    def test_failed_setup_removes_the_auth_file_again(self):
        # Left alone in an unconfigured folder, it would boot SilverBullet's
        # next start into the migration flow.
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=True, complete_status=500)
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(backend.auth_at_complete, expected_auth())
        self.assertEqual(os.listdir(self.data), [])
        self.assertEqual(backend.users, {})

    def test_setup_rejected_because_someone_finished_the_wizard_keeps_the_file(self):
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=True, complete_status=400)
        # The wizard was completed between our status check and our complete.
        self.put("users.json", "{}")
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(self.auth_file(), expected_auth())

    def test_server_stuck_in_setup_after_complete_is_a_failure(self):
        self.patch("SETUP_SWAP_TIMEOUT_SECONDS", -1)
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=True, stays_in_setup=True)
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(backend.logins, 0)

    def test_stranded_auth_file_in_migration_mode_is_removed(self):
        self.put("authentication.json", json.dumps(expected_auth()))
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=False)
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(os.listdir(self.data), [])
        self.assertEqual(backend.logins, 0)

    def test_migration_mode_with_other_files_touches_nothing(self):
        self.put("authentication.json", json.dumps(expected_auth(clientSecret="other")))
        self.put("index.md", "# legacy space")
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=False)
        with self.assertRaises(RuntimeError):
            self.run_pass(backend)
        self.assertEqual(sorted(os.listdir(self.data)), ["authentication.json", "index.md"])
        self.assertEqual(self.auth_file(), expected_auth(clientSecret="other"))

    def test_second_pass_after_setup_is_a_no_op(self):
        backend = FakeSilverBullet(owner_email="max@example.com", setup_mode=True)
        session = self.run_pass(backend)
        before = self.auth_bytes()
        backend.calls.clear()
        self.run_pass(backend, session)
        self.assertEqual(self.auth_bytes(), before)
        self.assertEqual([c for c in backend.calls if c[0] in ("POST", "DELETE")], [])


class NormalizeEmailTest(unittest.TestCase):
    def test_matches_silverbullet_normalization(self):
        # users.rs normalize_sso_email: trim, lowercase the domain only.
        self.assertEqual(sidecar.normalize_email("  Max@Example.COM "), "Max@example.com")


if __name__ == "__main__":
    unittest.main()
