import json
import unittest

from server.access import MAX_FAILURES, SESSION_SECONDS, AccessPolicy, new_access_code, normalize_code
from server.app import create_app
from tests.asgi_helper import WSClient, call_http, call_json, ws_first_message

REMOTE = ("192.168.1.50", 51000)
RHOST = "192.168.1.5:8000"
ROUTE = {"host": RHOST}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


class PolicyTests(unittest.TestCase):
    def test_codes(self):
        c = new_access_code()
        self.assertRegex(c, r"^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$")
        self.assertEqual(normalize_code(" ab12-cd34 "), "AB12CD34")

    def test_login_lockout_and_session_expiry(self):
        clock = Clock()
        p = AccessPolicy(code="ABCD-2345", shared=True, clock=clock)
        status, token = p.try_login("1.1.1.1", "abcd 2345")
        self.assertEqual(status, "ok")
        self.assertTrue(p.valid(token))
        clock.t += SESSION_SECONDS + 1
        self.assertFalse(p.valid(token))
        for i in range(MAX_FAILURES - 1):
            self.assertEqual(p.try_login("2.2.2.2", "nope")[0], "bad")
        self.assertEqual(p.try_login("2.2.2.2", "nope")[0], "locked")
        self.assertEqual(p.try_login("2.2.2.2", "ABCD-2345")[0], "locked")   # ni con el código bueno
        self.assertEqual(p.try_login("3.3.3.3", "ABCD-2345")[0], "ok")       # otra dirección no se ve afectada
        clock.t += 61
        self.assertEqual(p.try_login("2.2.2.2", "ABCD-2345")[0], "ok")

    def test_unsharing_and_new_code_close_sessions(self):
        p = AccessPolicy(code="ABCD-2345", shared=True)
        _, t1 = p.try_login("a", "ABCD2345")
        p.set_shared(False)
        self.assertFalse(p.valid(t1))
        p.set_shared(True)
        _, t2 = p.try_login("a", "ABCD2345")
        p.set_code("WXYZ-6789")
        self.assertFalse(p.valid(t2))


class SharedApp(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = create_app(token="tok", local_only=True, access_code="ABCD-2345", shared=True)

    async def login(self):
        s, d = await call_json(self.app, "POST", "/api/login", {"code": "abcd-2345"}, client=REMOTE, headers=ROUTE)
        return s

    async def cookie_for(self):
        # call_http no devuelve cabeceras: se toma el token directo de la política (es lo que iría en la cookie)
        _, token = self.app.state.policy.try_login("9.9.9.9", "ABCD-2345")
        return f"unity_screen_session={token}"

    async def test_unauthenticated_remote_is_sent_to_login(self):
        s, _ = await call_http(self.app, "GET", "/", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 302)
        s, _ = await call_http(self.app, "GET", "/api/status", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 401)
        s, body = await call_http(self.app, "GET", "/login", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 200)
        self.assertIn("Entrar".encode(), body)
        first = await ws_first_message(self.app, "/ws", client=REMOTE, headers=ROUTE)
        self.assertEqual((first["type"], first["code"]), ("websocket.close", 1008))

    async def test_wrong_and_right_code(self):
        s, d = await call_json(self.app, "POST", "/api/login", {"code": "XXXX-XXXX"}, client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 401)
        self.assertEqual(await self.login(), 200)

    async def test_lockout_returns_429(self):
        for _ in range(MAX_FAILURES - 1):
            await call_json(self.app, "POST", "/api/login", {"code": "no"}, client=REMOTE, headers=ROUTE)
        s, _ = await call_json(self.app, "POST", "/api/login", {"code": "no"}, client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 429)

    async def test_session_gives_access_but_not_secrets(self):
        cookie = await self.cookie_for()
        h = dict(ROUTE, cookie=cookie)
        s, d = await call_json(self.app, "GET", "/api/status", client=REMOTE, headers=h)
        self.assertEqual(s, 200)
        s, d = await call_json(self.app, "GET", "/api/whoami", client=REMOTE, headers=h)
        self.assertEqual((s, d), (200, {"remote": True, "shared": True}))
        for path in ("/api/info", "/api/share"):     # el token y el código no salen de esta PC
            s, _ = await call_json(self.app, "GET", path, client=REMOTE, headers=h)
            self.assertEqual(s, 403, path)
        s, _ = await call_json(self.app, "POST", "/api/share/code", {}, client=REMOTE,
                               headers=dict(h, origin="http://" + RHOST))
        self.assertEqual(s, 403)

    async def test_unsafe_requests_and_websocket_need_same_origin(self):
        cookie = await self.cookie_for()
        h = dict(ROUTE, cookie=cookie)
        s, _ = await call_json(self.app, "POST", "/api/logout", {}, client=REMOTE, headers=h)
        self.assertEqual(s, 401)    # sin Origin: rechazado (el middleware lo trata como no autenticado)
        s, _ = await call_json(self.app, "POST", "/api/logout", {}, client=REMOTE, headers=dict(h, origin="http://evil.example"))
        self.assertEqual(s, 401)
        first = await ws_first_message(self.app, "/ws", client=REMOTE, headers=dict(h, origin="http://evil.example"))
        self.assertEqual(first["type"], "websocket.close")
        async with WSClient(self.app, "/ws", client=REMOTE, headers=dict(h, origin="http://" + RHOST)) as ws:
            self.assertIn((await ws.recv())["type"], ("screen",))
        s, _ = await call_json(self.app, "POST", "/api/logout", {}, client=REMOTE, headers=dict(h, origin="http://" + RHOST))
        self.assertEqual(s, 200)
        s, _ = await call_json(self.app, "GET", "/api/status", client=REMOTE, headers=h)
        self.assertEqual(s, 401)    # la sesión quedó cerrada

    async def test_phone_endpoints_stay_open_with_their_own_token(self):
        s, _ = await call_http(self.app, "GET", "/api/ping", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 200)
        s, _ = await call_http(self.app, "POST", "/api/screen/frame", raw=b"x", client=REMOTE, headers=dict(ROUTE, **{"x-token": "mal"}))
        self.assertEqual(s, 401)

    async def test_local_window_unchanged_and_controls_sharing(self):
        s, d = await call_json(self.app, "GET", "/api/share")
        self.assertEqual((s, d["shared"], d["code"]), (200, True, "ABCD-2345"))
        s, d = await call_json(self.app, "POST", "/api/share", {"enabled": False})
        self.assertEqual((s, d["shared"], d["code"]), (200, False, ""))
        s, _ = await call_http(self.app, "GET", "/api/status", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 403)      # sin compartir: como antes
        s, _ = await call_http(self.app, "GET", "/login", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 403)
        s, d = await call_json(self.app, "POST", "/api/share", {"enabled": "si"})
        self.assertEqual(s, 400)
        s, d = await call_json(self.app, "POST", "/api/share", {"enabled": True})
        self.assertTrue(d["shared"])
        old = d["code"]
        s, d = await call_json(self.app, "POST", "/api/share/code", {})
        self.assertNotEqual(d["code"], old)

    async def test_default_is_not_shared(self):
        app = create_app(token="t", local_only=True)
        s, d = await call_json(app, "GET", "/api/share")
        self.assertFalse(d["shared"])
        s, _ = await call_http(app, "GET", "/api/status", client=REMOTE, headers=ROUTE)
        self.assertEqual(s, 403)


class ConfigCode(unittest.TestCase):
    def test_code_persists_and_can_be_replaced(self):
        import tempfile
        from pathlib import Path
        from server.config import load_or_create_access_code, load_or_create_token, save_access_code
        with tempfile.TemporaryDirectory() as d:
            a = load_or_create_access_code(Path(d))
            self.assertEqual(load_or_create_access_code(Path(d)), a)
            tok = load_or_create_token(Path(d))
            save_access_code("ABCD-2345", Path(d))
            self.assertEqual(load_or_create_access_code(Path(d)), "ABCD-2345")
            self.assertEqual(load_or_create_token(Path(d)), tok)    # no se pisan entre sí


if __name__ == "__main__":
    unittest.main()
