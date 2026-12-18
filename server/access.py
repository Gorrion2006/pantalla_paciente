"""Control de acceso del servidor Pantalla del paciente.

El teléfono Android puede enviar fotogramas o iniciar WebRTC con su token. La interfaz y la
configuración solo responden al equipo local, salvo que se active el acceso compartido mediante
código. Se validan Host y Origin para reducir riesgos de DNS rebinding y peticiones desde otros sitios.
"""
from __future__ import annotations

import hmac
import ipaddress
import secrets
import socket
import time
from http.cookies import SimpleCookie
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

OPEN_PATHS = frozenset({"/api/screen/frame", "/api/screen/ws", "/api/rtc/phone", "/api/ping"})
LOCAL_NAMES = frozenset({"localhost", "127.0.0.1", "::1"})
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
LOGIN_PATHS = frozenset({"/login", "/api/login"})   # abiertas solo mientras la visor está compartida

SESSION_COOKIE = "unity_screen_session"
SESSION_SECONDS = 8 * 3600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"   # sin 0/O ni 1/I: se dicta y se escribe sin confundirse
MAX_FAILURES = 5
LOCK_SECONDS = 60



def new_access_code() -> str:
    raw = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def normalize_code(text: object) -> str:
    return "".join(ch for ch in str(text).upper() if ch.isalnum())


class AccessPolicy:
    """Quién puede entrar además de esta PC. Con `shared` activo, otras PCs entran con el código de acceso: se obtiene una
    sesión (cookie) de 8 horas. Tras 5 códigos malos desde una misma dirección se bloquea 1 minuto."""

    def __init__(self, code: Optional[str] = None, shared: bool = False,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.code = code or new_access_code()
        self.shared = shared
        self.clock = clock
        self.sessions: Dict[str, float] = {}
        self.failures: Dict[str, Tuple[int, float]] = {}   # ip -> (fallos seguidos, bloqueado hasta)

    def set_shared(self, shared: bool) -> None:
        self.shared = shared
        if not shared:
            self.sessions.clear()    # al dejar de compartir se cierran todas las sesiones

    def set_code(self, code: str) -> None:
        self.code = code
        self.sessions.clear()

    def try_login(self, ip: str, text: object) -> Tuple[str, Optional[str]]:
        """('ok', token) | ('bad', None) | ('locked', None)"""
        now = self.clock()
        count, until = self.failures.get(ip, (0, 0.0))
        if until > now:
            return "locked", None
        if hmac.compare_digest(normalize_code(text).encode(), normalize_code(self.code).encode()):
            self.failures.pop(ip, None)
            token = secrets.token_urlsafe(32)
            self.sessions = {k: v for k, v in self.sessions.items() if v > now}
            self.sessions[token] = now + SESSION_SECONDS
            return "ok", token
        if len(self.failures) > 1000:
            self.failures.clear()
        count += 1
        if count >= MAX_FAILURES:
            self.failures[ip] = (0, now + LOCK_SECONDS)
            return "locked", None
        self.failures[ip] = (count, 0.0)
        return "bad", None

    def valid(self, token: Optional[str]) -> bool:
        if not token:
            return False
        exp = self.sessions.get(token)
        if exp is None:
            return False
        if exp <= self.clock():
            self.sessions.pop(token, None)
            return False
        return True

    def logout(self, token: Optional[str]) -> None:
        if token:
            self.sessions.pop(token, None)


def is_loopback(host: Optional[str]) -> bool:
    """True si la dirección es de este mismo equipo. Sin dirección (socket unix, pruebas) se trata como local."""
    if not host:
        return True
    if host == "localhost":
        return True
    try:
        addr = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        return False
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return addr.is_loopback


def host_header_is_local(value: Optional[str]) -> bool:
    """El nombre con que el navegador llegó al servidor debe ser localhost o 127.0.0.1 (no un dominio ajeno)."""
    if not value:
        return False
    try:
        name = urlsplit("//" + value).hostname   # quita el puerto y los corchetes de IPv6
    except ValueError:
        return False
    return name in LOCAL_NAMES


def origin_is_local(value: str) -> bool:
    try:
        name = urlsplit(value).hostname
    except ValueError:
        return False
    return name in LOCAL_NAMES


def lan_addresses() -> List[str]:
    """Direcciones IPv4 de esta PC en la red local (la de salida primero). Sirven para escribirlas en la app Unity."""
    found: List[str] = []

    def add(ip: str) -> None:
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            return
        if a.version != 4 or a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast:
            return
        if ip not in found:
            found.append(ip)

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))   # no envía nada: solo hace que el sistema elija la interfaz de salida
            add(s.getsockname()[0])
    except OSError:
        pass
    try:
        for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
            add(ip)
    except OSError:
        pass
    return found


def _header(scope: dict, name: bytes) -> Optional[str]:
    for k, v in scope.get("headers", []):
        if k == name:
            return v.decode("latin-1")
    return None


def _cookie(scope: dict, name: str) -> Optional[str]:
    raw = _header(scope, b"cookie")
    if not raw:
        return None
    try:
        jar = SimpleCookie()
        jar.load(raw)
    except Exception:
        return None
    morsel = jar.get(name)
    return morsel.value if morsel else None


def same_origin(scope: dict) -> bool:
    """El Origin (si lo hay) debe ser esta misma dirección. Las peticiones que cambian algo y los WebSocket lo exigen."""
    origin = _header(scope, b"origin")
    host = _header(scope, b"host")
    if origin is None:
        return scope["type"] == "http" and scope.get("method", "GET") in SAFE_METHODS
    try:
        return bool(host) and urlsplit(origin).netloc == host
    except ValueError:
        return False


class AccessMiddleware:
    """Middleware ASGI: ver el docstring del módulo."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        kind = scope["type"]
        if kind in ("http", "websocket") and scope["path"] not in OPEN_PATHS:
            policy: Optional[AccessPolicy] = getattr(getattr(scope.get("app"), "state", None), "policy", None)
            shared = bool(policy and policy.shared)
            if not self._local_ok(scope) and not (shared and self._remote_ok(scope, policy)):
                await self._deny(scope, receive, send, shared)
                return
        await self.app(scope, receive, send)

    @staticmethod
    def _remote_ok(scope: dict, policy: AccessPolicy) -> bool:
        if scope["path"] in LOGIN_PATHS:
            return True
        return policy.valid(_cookie(scope, SESSION_COOKIE)) and same_origin(scope)

    @staticmethod
    async def _deny(scope, receive, send, shared: bool) -> None:
        if scope["type"] == "websocket":
            await receive()   # websocket.connect
            await send({"type": "websocket.close", "code": 1008})
            return
        if shared and scope["path"] == "/" and scope.get("method", "GET") == "GET":
            await send({"type": "http.response.start", "status": 302,
                        "headers": [(b"location", b"/login"), (b"content-length", b"0")]})
            await send({"type": "http.response.body", "body": b""})
            return
        if shared:
            status, body = 401, b'{"detail":"Inicia sesion con el codigo de acceso"}'
        else:
            status, body = 403, b'{"detail":"Solo se puede usar desde el equipo donde corre la visor"}'
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _local_ok(scope: dict) -> bool:
        client = scope.get("client")
        if not is_loopback(client[0] if client else None):
            return False
        if not host_header_is_local(_header(scope, b"host")):
            return False
        origin = _header(scope, b"origin")
        if origin is not None and scope["type"] == "http" and scope.get("method", "GET") not in SAFE_METHODS:
            return origin_is_local(origin)
        if origin is not None and scope["type"] == "websocket":
            return origin_is_local(origin)
        return True


LocalOnlyMiddleware = AccessMiddleware   # nombre anterior
