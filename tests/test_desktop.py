import argparse
import json
import os
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import desktop
from server.config import load_or_create_token


class FakeProc:
    """Hace de ventana: durante 'wait' consulta el servidor, como lo haría la ventana real."""
    def __init__(self, cmd, probe):
        self.cmd = cmd
        self.probe = probe

        self.checked = False
        self.returncode = None

    def poll(self):
        if not self.checked:
            self.checked = True
            self.probe(self.cmd)
            return None
        self.returncode = 0
        return 0

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def terminate(self):
        self.returncode = 0

    def kill(self):
        self.returncode = 0


def args(**kw):
    base = dict(port=18000, share=False, token=None, no_window=False, browser=None, browser_arg=[])
    base.update(kw)
    return argparse.Namespace(**base)


class BrowserTests(unittest.TestCase):
    def test_find_absolute_and_which(self):
        self.assertEqual(desktop.find_browser(["/x/edge.exe", "/y/chrome.exe"], exists=lambda p: p == "/y/chrome.exe"),
                         "/y/chrome.exe")
        self.assertEqual(desktop.find_browser(["chromium"], which=lambda n: "/usr/bin/" + n), "/usr/bin/chromium")
        self.assertIsNone(desktop.find_browser(["/a", "b"], exists=lambda p: False, which=lambda n: None))

    def test_edge_preferred_over_chrome(self):
        self.assertEqual(desktop.find_browser(["/edge", "/chrome"], exists=lambda p: True), "/edge")

    def test_window_command(self):
        cmd = desktop.window_command("/b", "http://127.0.0.1:8000/", Path("/p"), ["--x"])
        self.assertEqual(cmd[0], "/b")
        self.assertIn("--app=http://127.0.0.1:8000/", cmd)
        self.assertTrue(any(c.startswith("--user-data-dir=") for c in cmd))
        self.assertEqual(cmd[-1], "--x")
        self.assertIn("--disable-features=WebRtcHideLocalIpsWithMdns", cmd)
        self.assertIn("--disable-background-mode", cmd)


class PortTests(unittest.TestCase):
    def test_pick_port_skips_busy(self):
        self.assertEqual(desktop.pick_port(8000, 5, is_free=lambda p: p >= 8002), 8002)
        self.assertIsNone(desktop.pick_port(8000, 3, is_free=lambda p: False))

    def test_port_free_real(self):
        import socket
        with socket.socket() as s:
            s.bind(("0.0.0.0", 0))
            s.listen()
            busy = s.getsockname()[1]
            self.assertFalse(desktop.port_free(busy))


class TokenTests(unittest.TestCase):
    def test_token_persists(self):
        with tempfile.TemporaryDirectory() as d:
            a = load_or_create_token(Path(d))
            self.assertRegex(a, r"^[0-9a-f]{8}$")
            self.assertEqual(load_or_create_token(Path(d)), a)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.msgs = []

    def run_desktop(self, a, probe=lambda cmd: None, **kw):
        launched = []

        def launch(cmd):
            launched.append(cmd)
            return FakeProc(cmd, probe)
        code = desktop.run(a, find=kw.pop("find", lambda: "/fake/edge"), launch=launch, notify=self.msgs.append,
                           require_ws=False, config_directory=Path(self.tmp.name), **kw)
        return code, launched

    def test_full_flow_server_up_while_window_open_and_down_after(self):
        seen = {}

        def probe(cmd):
            url = [c for c in cmd if c.startswith("--app=")][0][len("--app="):]
            seen["url"] = url
            html = urllib.request.urlopen(url, timeout=5).read()
            seen["title"] = "Pantalla del paciente".encode("utf-8") in html
            info = json.loads(urllib.request.urlopen(url + "api/info", timeout=5).read())
            seen["token"] = info["token"]
            seen["local_only"] = info["local_only"]
            seen["desktop"] = info["desktop"]
        code, launched = self.run_desktop(args(port=18100), probe)
        self.assertEqual(code, 0, self.msgs)
        self.assertTrue(seen["title"])
        self.assertTrue(seen["local_only"])
        self.assertTrue(seen["desktop"])
        self.assertEqual(seen["token"], load_or_create_token(Path(self.tmp.name)))
        self.assertEqual(len(launched), 1)
        with self.assertRaises(OSError):   # al cerrar la ventana el servidor ya no responde
            urllib.request.urlopen(seen["url"], timeout=2)


    def test_exit_button_stops_server_and_window(self):
        seen = {}

        def probe(cmd):
            url = [c for c in cmd if c.startswith("--app=")][0][len("--app="):]
            seen["url"] = url
            req = urllib.request.Request(url + "api/shutdown", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=5) as response:
                seen["response"] = json.loads(response.read())

        code, _ = self.run_desktop(args(port=18130), probe)
        self.assertEqual(code, 0, self.msgs)
        self.assertTrue(seen["response"]["ok"])
        with self.assertRaises(OSError):
            urllib.request.urlopen(seen["url"], timeout=2)

    def test_no_browser_aborts_before_starting_server(self):
        code, launched = self.run_desktop(args(port=18110), find=lambda: None)
        self.assertEqual(code, 2)
        self.assertEqual(launched, [])
        self.assertIn("Edge", self.msgs[0])
        with self.assertRaises(OSError):
            urllib.request.urlopen("http://127.0.0.1:18110/", timeout=2)

    def test_no_free_port(self):
        code, _ = self.run_desktop(args(), pick=lambda p: None)
        self.assertEqual(code, 2)
        self.assertIn("puertos libres", self.msgs[0])

    def test_missing_websocket_lib(self):
        with mock.patch.object(desktop, "ws_available", return_value=False):
            code = desktop.run(args(), notify=self.msgs.append, config_directory=Path(self.tmp.name))
        self.assertEqual(code, 2)
        self.assertIn("pip install", self.msgs[0])

    def test_launch_failure_reports_and_stops_server(self):
        def launch(cmd):
            raise FileNotFoundError("no existe")
        code = desktop.run(args(port=18120), find=lambda: "/fake", launch=launch, notify=self.msgs.append,
                           require_ws=False, config_directory=Path(self.tmp.name))
        self.assertEqual(code, 2)
        self.assertIn("No se pudo abrir la ventana", self.msgs[0])
        with self.assertRaises(OSError):
            urllib.request.urlopen("http://127.0.0.1:18120/", timeout=2)


if __name__ == "__main__":
    unittest.main()


class SingleInstanceTests(unittest.TestCase):
    def test_second_instance_is_refused_until_the_first_closes(self):
        import socket
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        first = desktop.acquire_single_instance(port)
        self.assertIsNotNone(first)
        self.assertIsNone(desktop.acquire_single_instance(port))
        first.close()
        again = desktop.acquire_single_instance(port)
        self.assertIsNotNone(again)
        again.close()


class FrozenPathTests(unittest.TestCase):
    def test_index_found_under_meipass_when_missing_next_to_code(self):
        import server.app as app_mod
        with tempfile.TemporaryDirectory() as d:
            idx = Path(d) / "server" / "static" / "index.html"
            idx.parent.mkdir(parents=True)
            idx.write_text("x")
            real = app_mod.Path(app_mod.__file__).parent / "static" / "index.html"
            with mock.patch.object(sys, "_MEIPASS", d, create=True), \
                    mock.patch.object(Path, "exists", lambda self: self == idx):
                self.assertEqual(app_mod._find_index(), idx)
            self.assertEqual(app_mod._find_index(), real)
