"""Cliente ASGI mínimo para probar server.app sin httpx ni un servidor real."""
import asyncio
import json
from typing import Any, Optional, Tuple

LOCAL_CLIENT = ("127.0.0.1", 50000)
LOCAL_HOST = "127.0.0.1:8000"


def _base_scope(kind: str, path: str, client=LOCAL_CLIENT) -> dict:
    return {
        "type": kind, "asgi": {"version": "3.0"}, "path": path, "raw_path": path.encode(),
        "root_path": "", "query_string": b"", "client": client, "server": ("testserver", 80),
    }


def _headers(extra: Optional[dict], base: Optional[dict] = None) -> list:
    merged = {"host": LOCAL_HOST}
    merged.update({k.lower(): v for k, v in (base or {}).items()})
    merged.update({k.lower(): v for k, v in (extra or {}).items()})   # lo que pide la prueba pisa lo de por defecto
    return [(k.encode(), v.encode()) for k, v in merged.items()]


async def call_http(app, method: str, path: str, body: Any = None, raw: Optional[bytes] = None,
                    headers: Optional[dict] = None, content_type: str = "application/json",
                    client=LOCAL_CLIENT) -> Tuple[int, bytes]:
    payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    scope = _base_scope("http", path, client)
    base = {"content-type": content_type, "content-length": str(len(payload))}
    scope.update({"http_version": "1.1", "method": method, "scheme": "http", "headers": _headers(headers, base)})
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await asyncio.sleep(3600)

    status = 0
    chunks = []

    async def send(msg):
        nonlocal status
        if msg["type"] == "http.response.start":
            status = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    await app(scope, receive, send)
    return status, b"".join(chunks)


async def call_json(app, method: str, path: str, body: Any = None, raw: Optional[bytes] = None,
                    headers: Optional[dict] = None, client=LOCAL_CLIENT):
    status, data = await call_http(app, method, path, body, raw, headers=headers, client=client)
    return status, (json.loads(data) if data else None)


class HTTPStream:
    """Respuesta HTTP que no termina (p. ej. MJPEG): se lee trozo a trozo y al salir se corta la conexión."""

    def __init__(self, app, path: str, client=LOCAL_CLIENT, headers: Optional[dict] = None) -> None:
        self.app = app
        self.path = path
        self.client = client
        self.extra_headers = headers
        self.status = 0
        self.headers: dict = {}
        self._recv: asyncio.Queue = asyncio.Queue()
        self._out: asyncio.Queue = asyncio.Queue()
        self.task: Optional[asyncio.Task] = None

    async def __aenter__(self) -> "HTTPStream":
        scope = _base_scope("http", self.path, self.client)
        scope.update({"http_version": "1.1", "method": "GET", "scheme": "http",
                      "headers": _headers(self.extra_headers)})
        await self._recv.put({"type": "http.request", "body": b"", "more_body": False})
        self.task = asyncio.create_task(self.app(scope, self._recv.get, self._out.put))
        start = await asyncio.wait_for(self._out.get(), 3)
        assert start["type"] == "http.response.start", start
        self.status = start["status"]
        self.headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
        return self

    async def chunk(self, timeout: float = 3.0) -> bytes:
        msg = await asyncio.wait_for(self._out.get(), timeout)
        assert msg["type"] == "http.response.body", msg
        return msg.get("body", b"")

    async def __aexit__(self, *exc) -> None:
        await self._recv.put({"type": "http.disconnect"})
        await asyncio.wait_for(self.task, 3)


class WSClient:
    def __init__(self, app, path: str = "/ws", client=LOCAL_CLIENT, headers: Optional[dict] = None) -> None:
        self.app = app
        self.path = path
        self.client = client
        self.extra_headers = headers
        self._in: asyncio.Queue = asyncio.Queue()
        self._out: asyncio.Queue = asyncio.Queue()
        self.task: Optional[asyncio.Task] = None

    async def __aenter__(self) -> "WSClient":
        scope = _base_scope("websocket", self.path, self.client)
        scope.update({"scheme": "ws", "headers": _headers(self.extra_headers), "subprotocols": []})
        await self._in.put({"type": "websocket.connect"})
        self.task = asyncio.create_task(self.app(scope, self._in.get, self._out.put))
        first = await asyncio.wait_for(self._out.get(), 2)
        assert first["type"] == "websocket.accept", first
        return self

    async def recv(self, timeout: float = 3.0) -> dict:
        msg = await asyncio.wait_for(self._out.get(), timeout)
        assert msg["type"] == "websocket.send", msg
        return json.loads(msg["text"])

    async def __aexit__(self, *exc) -> None:
        await self._in.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(self.task, 3)


async def ws_first_message(app, path: str, client=LOCAL_CLIENT, headers: Optional[dict] = None) -> dict:
    """Abre un WebSocket y devuelve el primer mensaje que el servidor envía (accept, close...)."""
    scope = _base_scope("websocket", path, client)
    scope.update({"scheme": "ws", "headers": _headers(headers), "subprotocols": []})
    inbox: asyncio.Queue = asyncio.Queue()
    outbox: asyncio.Queue = asyncio.Queue()
    await inbox.put({"type": "websocket.connect"})
    task = asyncio.create_task(app(scope, inbox.get, outbox.put))
    try:
        return await asyncio.wait_for(outbox.get(), 2)
    finally:
        await inbox.put({"type": "websocket.disconnect", "code": 1000})
        await asyncio.wait_for(task, 3)
