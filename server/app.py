"""Servidor local para recibir y compartir la vista de una cámara de Unity (Android)."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Optional

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket

from .access import (SESSION_COOKIE, SESSION_SECONDS, AccessMiddleware, AccessPolicy, _cookie,
                     is_loopback, lan_addresses, new_access_code, same_origin)
from .config import save_access_code
from .screen import BOUNDARY, MAX_FRAME_BYTES, ScreenRelay
from .signal import Peer, SignalHub


def _find_index() -> Path:
    here = Path(__file__).parent / "static" / "index.html"
    import sys
    bundle = getattr(sys, "_MEIPASS", None)
    if not here.exists() and bundle:
        here = Path(bundle) / "server" / "static" / "index.html"
    return here


INDEX = _find_index()
LOGIN = INDEX.parent / "login.html"
NO_STORE = {"Cache-Control": "no-store"}


class ApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status, self.detail = status, detail


async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse({"detail": exc.detail}, status_code=exc.status)


class EventHub:
    """Distribuye estados de pantalla a las ventanas web conectadas."""
    def __init__(self):
        self.clients: set[asyncio.Queue] = set()

    def subscribe(self):
        q = asyncio.Queue(maxsize=32)
        self.clients.add(q)
        return q

    def unsubscribe(self, q):
        self.clients.discard(q)

    def publish(self, message):
        for q in tuple(self.clients):
            if q.full():
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
            q.put_nowait(message)


async def index(request: Request) -> HTMLResponse:
    return HTMLResponse(INDEX.read_text(encoding="utf-8"), headers=NO_STORE)


async def api_ping(request: Request) -> JSONResponse:
    return JSONResponse({"ok": True, "app": "unity-screen-share"}, headers=NO_STORE)


async def api_info(request: Request) -> JSONResponse:
    client = request.client.host if request.client else None
    if not is_loopback(client):
        raise ApiError(403, "Solo se puede consultar desde el equipo donde corre el servidor")
    ips = await asyncio.to_thread(lan_addresses)
    return JSONResponse({"port": request.url.port or 80, "ips": ips,
                         "token": request.app.state.relay.token or "",
                         "local_only": request.app.state.local_only,
                         "desktop": request.app.state.shutdown_event is not None}, headers=NO_STORE)


def _require_local(request: Request) -> None:
    client = request.client.host if request.client else None
    if not is_loopback(client):
        raise ApiError(403, "Solo se puede hacer desde el equipo donde corre el servidor")


async def api_shutdown(request: Request) -> JSONResponse:
    """Solicita cerrar el lanzador de escritorio; nunca permite apagarlo desde otro equipo."""
    _require_local(request)
    event = request.app.state.shutdown_event
    if event is None:
        raise ApiError(404, "La salida desde la página solo está disponible en la aplicación de escritorio")
    event.set()
    return JSONResponse({"ok": True, "message": "Cerrando la aplicación…"}, headers=NO_STORE)


async def login_page(request: Request) -> Response:
    if not request.app.state.policy.shared:
        raise ApiError(404, "No encontrado")
    return HTMLResponse(LOGIN.read_text(encoding="utf-8"), headers=NO_STORE)


async def api_login(request: Request) -> Response:
    policy: AccessPolicy = request.app.state.policy
    if not policy.shared:
        raise ApiError(403, "El servidor no está compartido")
    if request.headers.get("origin") is not None and not same_origin(request.scope):
        raise ApiError(403, "Origen no permitido")
    try:
        code = (await request.json()).get("code", "")
    except (ValueError, AttributeError):
        raise ApiError(400, "Cuerpo inválido")
    ip = request.client.host if request.client else "?"
    status, token = policy.try_login(ip, code)
    if status == "locked":
        raise ApiError(429, "Demasiados intentos. Espera un minuto.")
    if status == "bad":
        raise ApiError(401, "Código incorrecto")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(SESSION_COOKIE, token, max_age=SESSION_SECONDS, httponly=True, samesite="strict", path="/")
    return resp


async def api_logout(request: Request) -> Response:
    request.app.state.policy.logout(_cookie(request.scope, SESSION_COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(SESSION_COOKIE, path="/")
    return resp


async def api_whoami(request: Request) -> JSONResponse:
    client = request.client.host if request.client else None
    return JSONResponse({"remote": not is_loopback(client), "shared": request.app.state.policy.shared}, headers=NO_STORE)


async def _share_state(request: Request) -> dict:
    policy = request.app.state.policy
    port = request.url.port or 80
    ips = await asyncio.to_thread(lan_addresses) if policy.shared else []
    return {"shared": policy.shared, "code": policy.code if policy.shared else "", "port": port,
            "urls": [f"http://{ip}:{port}/" for ip in ips]}


async def api_share(request: Request) -> JSONResponse:
    _require_local(request)
    policy = request.app.state.policy
    if request.method == "POST":
        try:
            enabled = (await request.json()).get("enabled")
        except (ValueError, AttributeError):
            raise ApiError(400, "Cuerpo inválido")
        if not isinstance(enabled, bool):
            raise ApiError(400, "Falta 'enabled' (true o false)")
        policy.set_shared(enabled)
    return JSONResponse(await _share_state(request), headers=NO_STORE)


async def api_share_code(request: Request) -> JSONResponse:
    _require_local(request)
    app = request.app
    code = new_access_code()
    app.state.policy.set_code(code)
    if app.state.config_directory is not None:
        try:
            save_access_code(code, app.state.config_directory)
        except OSError:
            pass
    return JSONResponse(await _share_state(request), headers=NO_STORE)


async def api_screen_frame(request: Request) -> Response:
    relay: ScreenRelay = request.app.state.relay
    if not relay.authorized(request.headers.get("x-token")):
        raise ApiError(401, "Token incorrecto")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_FRAME_BYTES:
        raise ApiError(413, "Fotograma demasiado grande")
    chunks, total = [], 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_FRAME_BYTES:
            raise ApiError(413, "Fotograma demasiado grande")
        chunks.append(chunk)
    was_active = relay.is_active()
    try:
        relay.push(b"".join(chunks), scene=request.headers.get("x-scene", ""),
                   client=request.client.host if request.client else "",
                   flip=request.headers.get("x-flip", "") == "1")
    except ValueError as exc:
        raise ApiError(415, str(exc))
    if not was_active:
        request.app.state.events.publish(relay.status())
    return Response(status_code=204)


async def _signal_session(websocket: WebSocket, peer: Peer) -> None:
    hub: SignalHub = websocket.app.state.signal
    async def writer():
        while True:
            await websocket.send_json(await peer.queue.get())
    task = asyncio.create_task(writer())
    try:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                return
            if msg.get("text") is not None:
                hub.on_message(peer, msg["text"])
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await task
        hub.remove(peer)


async def api_rtc_phone(websocket: WebSocket) -> None:
    app = websocket.app
    token = websocket.headers.get("x-token") or websocket.query_params.get("token")
    if not app.state.relay.authorized(token):
        await websocket.close(code=1008)
        return
    peer = app.state.signal.add_phone(websocket.query_params.get("name", ""),
                                      websocket.client.host if websocket.client else "")
    if peer is None:
        await websocket.close(code=1013)
        return
    await websocket.accept()
    await _signal_session(websocket, peer)


async def api_rtc_viewer(websocket: WebSocket) -> None:
    peer = websocket.app.state.signal.add_viewer()
    if peer is None:
        await websocket.close(code=1013)
        return
    await websocket.accept()
    await _signal_session(websocket, peer)


async def api_screen_ws(websocket: WebSocket) -> None:
    app, relay = websocket.app, websocket.app.state.relay
    token = websocket.headers.get("x-token") or websocket.query_params.get("token")
    if not relay.authorized(token):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    scene, flip, bad = "", False, 0
    client = websocket.client.host if websocket.client else ""
    while True:
        msg = await websocket.receive()
        if msg["type"] == "websocket.disconnect":
            return
        if msg.get("text") is not None:
            try:
                meta = json.loads(msg["text"])
                scene, flip = str(meta.get("scene", scene)), bool(meta.get("flip", flip))
            except (ValueError, AttributeError):
                pass
            continue
        data = msg.get("bytes") or b""
        if len(data) > MAX_FRAME_BYTES:
            await websocket.close(code=1009)
            return
        was_active = relay.is_active()
        try:
            relay.push(data, scene=scene, client=client, flip=flip)
            bad = 0
        except ValueError:
            bad += 1
            if bad >= 20:
                await websocket.close(code=1003)
                return
            continue
        if not was_active:
            app.state.events.publish(relay.status())


async def screen_mjpeg(request: Request) -> StreamingResponse:
    return StreamingResponse(request.app.state.relay.mjpeg(),
        media_type=f"multipart/x-mixed-replace; boundary={BOUNDARY}", headers=NO_STORE)


async def screen_latest(request: Request) -> Response:
    frame = request.app.state.relay.frame
    if frame is None:
        raise ApiError(404, "Todavía no ha llegado ningún fotograma")
    return Response(frame, media_type="image/jpeg", headers=NO_STORE)


async def ws_endpoint(websocket: WebSocket) -> None:
    state = websocket.app.state
    await websocket.accept()
    q = state.events.subscribe()
    async def sender():
        await websocket.send_json(state.relay.status())
        while True:
            await websocket.send_json(await q.get())
    async def receiver():
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                return
    tasks = [asyncio.create_task(sender()), asyncio.create_task(receiver())]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        state.events.unsubscribe(q)


async def _screen_status_loop(app: Starlette):
    while True:
        await asyncio.sleep(1)
        app.state.events.publish(app.state.relay.status())


@contextlib.asynccontextmanager
async def lifespan(app: Starlette):
    task = asyncio.create_task(_screen_status_loop(app))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def create_app(token: Optional[str] = None, local_only: Optional[bool] = None, access_code: Optional[str] = None,
               shared: bool = False, config_directory=None,
               shutdown_event: Optional[threading.Event] = None) -> Starlette:
    """Crea el servidor de pantalla. El celular envía JPEG/WebRTC con token; el visor web puede compartirse."""
    if token is None:
        token = os.environ.get("UNITY_SCREEN_TOKEN")
    if local_only is None:
        local_only = os.environ.get("UNITY_SCREEN_LOCAL_ONLY", "1") == "1"
    app = Starlette(routes=[
        Route("/", index), Route("/api/ping", api_ping), Route("/login", login_page),
        Route("/api/login", api_login, methods=["POST"]), Route("/api/logout", api_logout, methods=["POST"]),
        Route("/api/shutdown", api_shutdown, methods=["POST"]), Route("/api/whoami", api_whoami), Route("/api/share", api_share, methods=["GET", "POST"]),
        Route("/api/share/code", api_share_code, methods=["POST"]), Route("/api/info", api_info),
        Route("/api/status", lambda req: JSONResponse(req.app.state.relay.status())),
        Route("/api/screen/frame", api_screen_frame, methods=["POST"]),
        WebSocketRoute("/api/screen/ws", api_screen_ws), WebSocketRoute("/api/rtc/phone", api_rtc_phone),
        WebSocketRoute("/api/rtc/viewer", api_rtc_viewer), Route("/api/screen/latest.jpg", screen_latest),
        Route("/screen.mjpg", screen_mjpeg), WebSocketRoute("/ws", ws_endpoint),
    ], middleware=[Middleware(AccessMiddleware)] if local_only else [],
       exception_handlers={ApiError: _api_error}, lifespan=lifespan)
    app.state.events = EventHub()
    app.state.local_only = bool(local_only)
    app.state.relay = ScreenRelay(token=token)
    app.state.signal = SignalHub()
    app.state.policy = AccessPolicy(code=access_code, shared=bool(shared and local_only))
    app.state.config_directory = config_directory
    app.state.shutdown_event = shutdown_event
    return app


app = create_app()
