"""Relé de la pantalla del paciente.

La app móvil (Unity) envía fotogramas JPEG con  POST /api/screen/frame  y el servidor los
reparte a los navegadores como MJPEG (GET /screen.mjpg). Se guarda solo el último fotograma:
si un navegador va lento, se salta fotogramas en vez de acumular retraso.
"""
from __future__ import annotations

import asyncio
import hmac
import time
from collections import deque
from typing import AsyncIterator, Deque, Dict, Optional, Tuple

MAX_FRAME_BYTES = 2_000_000   # un JPEG de 640x360 pesa ~30-60 KB; esto es un tope de seguridad
ACTIVE_WINDOW = 3.0           # segundos sin fotogramas para considerar que se perdió la señal
BOUNDARY = "frame"

# Marcadores SOFn (inicio de trama): el JPEG guarda aquí su alto y ancho.
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def jpeg_size(data: bytes) -> Optional[Tuple[int, int]]:
    """(ancho, alto) de un JPEG leyendo su cabecera; None si no parece un JPEG legible."""
    n = len(data)
    if n < 4 or data[:3] != b"\xff\xd8\xff":
        return None
    i = 2
    while i + 4 <= n:
        if data[i] != 0xFF:
            return None
        marker = data[i + 1]
        if marker == 0xFF:                       # byte de relleno
            i += 1
            continue
        if marker == 0x01 or 0xD0 <= marker <= 0xD8:   # marcadores sin longitud
            i += 2
            continue
        if marker == 0xD9:
            return None
        seg = (data[i + 2] << 8) | data[i + 3]
        if seg < 2:
            return None
        if marker in _SOF:
            if i + 9 > n:
                return None
            h = (data[i + 5] << 8) | data[i + 6]
            w = (data[i + 7] << 8) | data[i + 8]
            return (w, h) if w and h else None
        i += 2 + seg
    return None


def _clean(text: str, limit: int = 80) -> str:
    return "".join(ch for ch in text if ch.isprintable())[:limit]


class ScreenRelay:
    def __init__(self, token: Optional[str] = None) -> None:
        self.token = token or None
        self.frame: Optional[bytes] = None
        self.seq = 0
        self.size: Optional[Tuple[int, int]] = None
        self.scene = ""
        self.client = ""
        self.flip = False
        self.frames = 0
        self.last_at: Optional[float] = None
        self._times: Deque[float] = deque(maxlen=30)
        self._ev: Optional[asyncio.Event] = None   # se crea dentro del bucle de eventos

    # -- Entrada -------------------------------------------------------------------
    def authorized(self, supplied: Optional[str]) -> bool:
        if not self.token:
            return True
        return supplied is not None and hmac.compare_digest(supplied.encode(), self.token.encode())

    def push(self, data: bytes, scene: str = "", client: str = "", flip: bool = False,
             now: Optional[float] = None) -> Tuple[int, int]:
        size = jpeg_size(data)
        if size is None:
            raise ValueError("El cuerpo no es un JPEG válido")
        now = time.monotonic() if now is None else now
        self.frame, self.size = data, size
        self.seq += 1
        self.frames += 1
        self.scene, self.client, self.flip = _clean(scene), _clean(client, 45), flip
        self.last_at = now
        self._times.append(now)
        ev, self._ev = self._ev, None   # despierta a quienes esperaban un fotograma nuevo
        if ev is not None:
            ev.set()
        return size

    # -- Estado --------------------------------------------------------------------
    def is_active(self, now: Optional[float] = None) -> bool:
        now = time.monotonic() if now is None else now
        return self.last_at is not None and now - self.last_at <= ACTIVE_WINDOW

    def fps(self) -> float:
        if len(self._times) < 2:
            return 0.0
        dt = self._times[-1] - self._times[0]
        return (len(self._times) - 1) / dt if dt > 0 else 0.0

    def status(self, now: Optional[float] = None) -> Dict[str, object]:
        active = self.is_active(now)
        return {
            "type": "screen", "active": active,
            "fps": round(self.fps(), 1) if active else 0.0,
            "w": self.size[0] if self.size else 0, "h": self.size[1] if self.size else 0,
            "kb": round(len(self.frame) / 1024, 1) if self.frame else 0.0,
            "scene": self.scene, "client": self.client, "flip": self.flip, "frames": self.frames,
        }

    # -- Salida --------------------------------------------------------------------
    async def wait_newer(self, seq: int, timeout: float) -> None:
        if self.seq != seq:
            return
        if self._ev is None:
            self._ev = asyncio.Event()
        try:
            await asyncio.wait_for(self._ev.wait(), timeout)
        except asyncio.TimeoutError:
            pass

    async def mjpeg(self) -> AsyncIterator[bytes]:
        """Cuerpo multipart/x-mixed-replace. Al conectar solo envía el fotograma actual si es reciente."""
        last = 0 if self.is_active() else self.seq
        while True:
            if self.seq != last and self.frame is not None:
                last = self.seq
                frame = self.frame
                yield (f"--{BOUNDARY}\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n\r\n"
                       .encode("ascii") + frame + b"\r\n")
            else:
                await self.wait_newer(last, 15.0)
