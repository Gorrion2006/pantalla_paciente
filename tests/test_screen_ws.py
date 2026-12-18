import asyncio
import json
import unittest

from server.app import create_app
from tests.asgi_helper import _base_scope, _headers, call_http

LAN = ("192.168.1.23", 51234)
MINI_JPEG = bytes.fromhex("ffd8ffc0000b080010002001011100ffd9")   # 32x16


class Phone:
    """Cliente WebSocket en bruto: permite mandar mensajes binarios y de texto, como la app Unity."""

    def __init__(self, app, path="/api/screen/ws", client=LAN, headers=None):
        self.app, self.path, self.client, self.headers = app, path, client, headers
        self.inbox, self.outbox = asyncio.Queue(), asyncio.Queue()

    async def __aenter__(self):
        scope = _base_scope("websocket", self.path, self.client)
        scope.update({"scheme": "ws", "headers": _headers(self.headers), "subprotocols": []})
        await self.inbox.put({"type": "websocket.connect"})
        self.task = asyncio.create_task(self.app(scope, self.inbox.get, self.outbox.put))
        self.first = await asyncio.wait_for(self.outbox.get(), 2)
        return self

    async def send_bytes(self, data):
        await self.inbox.put({"type": "websocket.receive", "bytes": data})

    async def send_text(self, text):
        await self.inbox.put({"type": "websocket.receive", "text": text})

    async def settle(self):
        await asyncio.sleep(0.05)

    async def __aexit__(self, *exc):
        await self.inbox.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(self.task, 3)


class ScreenWS(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = create_app(token="abc12345", local_only=True)

    async def test_streams_frames_with_token_from_lan_client(self):
        async with Phone(self.app, headers={"x-token": "abc12345"}) as ph:
            self.assertEqual(ph.first["type"], "websocket.accept")
            await ph.send_text(json.dumps({"scene": "Aracnofobia_1", "flip": True}))
            await ph.send_bytes(MINI_JPEG)
            await ph.settle()
        st = self.app.state.relay.status()
        self.assertEqual((st["frames"], st["w"], st["h"]), (1, 32, 16))
        self.assertEqual(st["scene"], "Aracnofobia_1")
        self.assertTrue(st["flip"])
        self.assertEqual(st["client"], "192.168.1.23")
        s, body = await call_http(self.app, "GET", "/api/screen/latest.jpg", client=("127.0.0.1", 1))
        self.assertEqual((s, body), (200, MINI_JPEG))

    async def test_token_in_query_string_also_works(self):
        async with Phone(self.app, path="/api/screen/ws") as ph:   # sin cabecera y sin query: rechazado
            self.assertEqual(ph.first["type"], "websocket.close")
        scope_path = "/api/screen/ws"
        ph = Phone(self.app, path=scope_path)
        scope = _base_scope("websocket", scope_path, LAN)
        scope.update({"scheme": "ws", "headers": _headers(None), "subprotocols": [], "query_string": b"token=abc12345"})
        inbox, out = asyncio.Queue(), asyncio.Queue()
        await inbox.put({"type": "websocket.connect"})
        task = asyncio.create_task(self.app(scope, inbox.get, out.put))
        self.assertEqual((await asyncio.wait_for(out.get(), 2))["type"], "websocket.accept")
        await inbox.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 3)

    async def test_wrong_token_is_refused_before_accept(self):
        async with Phone(self.app, headers={"x-token": "otra"}) as ph:
            self.assertEqual(ph.first["type"], "websocket.close")
            self.assertEqual(ph.first["code"], 1008)
        self.assertEqual(self.app.state.relay.status()["frames"], 0)

    async def test_non_jpeg_messages_are_ignored_then_connection_closed(self):
        async with Phone(self.app, headers={"x-token": "abc12345"}) as ph:
            await ph.send_bytes(b"basura" * 10)
            await ph.settle()
            self.assertEqual(self.app.state.relay.status()["frames"], 0)
            for _ in range(25):
                await ph.send_bytes(b"basura")
            await ph.settle()
            closed = [m for m in iter_queue(ph.outbox) if m["type"] == "websocket.close"]
            self.assertTrue(closed and closed[0]["code"] == 1003)

    async def test_oversized_frame_closes_connection(self):
        async with Phone(self.app, headers={"x-token": "abc12345"}) as ph:
            await ph.send_bytes(b"\xff\xd8\xff" + b"0" * 2_100_000)
            await ph.settle()
            closed = [m for m in iter_queue(ph.outbox) if m["type"] == "websocket.close"]
            self.assertTrue(closed and closed[0]["code"] == 1009)

    async def test_bad_metadata_text_does_not_break_the_stream(self):
        async with Phone(self.app, headers={"x-token": "abc12345"}) as ph:
            await ph.send_text("esto no es json")
            await ph.send_text("[1,2,3]")
            await ph.send_bytes(MINI_JPEG)
            await ph.settle()
        self.assertEqual(self.app.state.relay.status()["frames"], 1)


    async def test_http_jpeg_endpoint_accepts_valid_frame_with_token(self):
        status, _ = await call_http(self.app, "POST", "/api/screen/frame", raw=MINI_JPEG,
                                    client=LAN, headers={"x-token": "abc12345"},
                                    content_type="image/jpeg")
        self.assertEqual(status, 204)
        self.assertEqual(self.app.state.relay.status()["frames"], 1)

    async def test_http_jpeg_endpoint_rejects_wrong_token(self):
        status, _ = await call_http(self.app, "POST", "/api/screen/frame", raw=MINI_JPEG,
                                    client=LAN, headers={"x-token": "bad"},
                                    content_type="image/jpeg")
        self.assertEqual(status, 401)

    async def test_ui_websocket_is_still_local_only(self):
        async with Phone(self.app, path="/ws", headers={"x-token": "abc12345"}) as ph:
            self.assertEqual(ph.first["type"], "websocket.close")


def iter_queue(q):
    while not q.empty():
        yield q.get_nowait()


if __name__ == "__main__":
    unittest.main()
