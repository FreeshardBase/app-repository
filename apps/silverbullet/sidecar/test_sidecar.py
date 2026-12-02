"""Tests for the SilverBullet owner-provisioning sidecar.

Run: python3 -m unittest -v (from this directory).

Each test drives reconcile() against a fake that models SilverBullet 3.0.1's
Dashboard login and admin users API (status codes and body shapes as observed
against the real server) plus core's owner endpoint, then asserts the side
effects a real pass would produce.
"""
import unittest
import urllib.parse

import sidecar

PROVIDER = "3495addc-c58b-4245-89ac-ca34a083f327"
SYSTEM_PW = "syssecret"


class FakeSilverBullet:
    """Minimal model of SilverBullet's /.dashboard/api + core's /internal/owner."""

    def __init__(self, owner_email, owner_status=200, users=None):
        self.owner_email = owner_email
        self.owner_status = owner_status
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


class ReconcileTest(unittest.TestCase):
    def setUp(self):
        for name, value in {"SYSTEM_PASSWORD": SYSTEM_PW, "PROVIDER_ID": PROVIDER,
                            "OWNER_USERNAME": "owner"}.items():
            self.patch(name, value)

    def patch(self, name, value):
        original = getattr(sidecar, name)
        self.addCleanup(setattr, sidecar, name, original)
        setattr(sidecar, name, value)

    def run_pass(self, backend, session=None):
        self.patch("_api", backend.api)
        session = session or sidecar.Session()
        sidecar.reconcile(session)
        return session

    def writes(self, backend):
        return [c for c in backend.calls if c[0] in ("POST", "DELETE") and "/admin/" in c[1]]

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


class NormalizeEmailTest(unittest.TestCase):
    def test_matches_silverbullet_normalization(self):
        # users.rs normalize_sso_email: trim, lowercase the domain only.
        self.assertEqual(sidecar.normalize_email("  Max@Example.COM "), "Max@example.com")


if __name__ == "__main__":
    unittest.main()
