import unittest
import threading
from server.app import create_app
from tests.asgi_helper import call_http, call_json

class ScreenOnlyTests(unittest.IsolatedAsyncioTestCase):
    async def test_removed_hardware_routes_are_not_present(self):
        app = create_app()
        for path in ("/api/ports", "/api/source", "/api/cmd"):
            status, _ = await call_http(app, "GET", path)
            self.assertEqual(status, 404, path)

    async def test_panel_has_only_screen_share_identity(self):
        app = create_app()
        status, body = await call_http(app, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Pantalla del paciente", body)
        self.assertNotIn(b"Biometr", body)
        self.assertNotIn(b"Sensor", body)

class DesktopShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def test_shutdown_button_sets_event_from_local_pc(self):
        event = threading.Event()
        app = create_app(shutdown_event=event)
        status, body = await call_json(app, "POST", "/api/shutdown", {})
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        self.assertTrue(event.is_set())

    async def test_shutdown_is_rejected_from_another_device(self):
        event = threading.Event()
        app = create_app(shutdown_event=event)
        status, _ = await call_http(app, "POST", "/api/shutdown", {}, client=("192.168.1.20", 50000))
        self.assertEqual(status, 403)
        self.assertFalse(event.is_set())
