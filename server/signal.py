"""Señalización WebRTC: punto de encuentro entre los celulares (que emiten video) y la consola (que lo ve).

El video NO pasa por aquí: va directo del celular al navegador de la consola. El servidor solo presenta a los dos
lados y les pasa los mensajes de negociación (SDP e ICE), como hace AnyDesk con su código de conexión.

Protocolo (mensajes JSON de texto):
  celular -> servidor   {"type":"meta","scene":"..."}                  escena actual
                        {"type":"signal","to":"v1","data":{...}}        negociación hacia un visor
  servidor -> celular   {"type":"hello","id":"p1"}
                        {"type":"viewer_join","viewer":"v1"}            un visor quiere verte: crea la oferta
                        {"type":"viewer_leave","viewer":"v1"}
                        {"type":"signal","from":"v1","data":{...}}
  visor -> servidor     {"type":"watch","device":"p1"} / {"type":"unwatch"}
                        {"type":"signal","data":{...}}                  va al celular que está viendo
  servidor -> visor     {"type":"hello","id":"v1"}
                        {"type":"devices","devices":[{"id","name","scene","ip","viewers"}]}
                        {"type":"signal","from":"p1","data":{...}}
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List, Optional, Set

MAX_PHONES = 16
MAX_VIEWERS = 8
MAX_MESSAGE_CHARS = 65536     # un SDP pesa unos pocos KB; esto es un tope de seguridad
QUEUE_LIMIT = 200


def clean_text(text: Any, limit: int = 40) -> str:
    return "".join(ch for ch in str(text) if ch.isprintable())[:limit]


class Peer:
    def __init__(self, pid: str, kind: str, name: str = "", ip: str = "") -> None:
        self.id = pid
        self.kind = kind                       # "phone" | "viewer"
        self.name = name
        self.ip = ip
        self.scene = ""
        self.watching: Optional[str] = None    # visor: id del celular que ve
        self.viewers: Set[str] = set()         # celular: visores que lo ven
        self.queue: "asyncio.Queue[dict]" = asyncio.Queue()

    def send(self, msg: dict) -> None:
        if self.queue.qsize() < QUEUE_LIMIT:   # un cliente que no lee no debe acumular memoria sin límite
            self.queue.put_nowait(msg)


class SignalHub:
    def __init__(self) -> None:
        self.phones: Dict[str, Peer] = {}
        self.viewers: Dict[str, Peer] = {}
        self._n = 0

    # -- altas y bajas -----------------------------------------------------------
    def add_phone(self, name: str, ip: str = "") -> Optional[Peer]:
        if len(self.phones) >= MAX_PHONES:
            return None
        self._n += 1
        peer = Peer(f"p{self._n}", "phone", clean_text(name) or f"Celular {self._n}", ip)
        self.phones[peer.id] = peer
        peer.send({"type": "hello", "id": peer.id})
        self._broadcast_devices()
        return peer

    def add_viewer(self) -> Optional[Peer]:
        if len(self.viewers) >= MAX_VIEWERS:
            return None
        self._n += 1
        peer = Peer(f"v{self._n}", "viewer")
        self.viewers[peer.id] = peer
        peer.send({"type": "hello", "id": peer.id})
        peer.send(self._devices_message())
        return peer

    def remove(self, peer: Peer) -> None:
        if peer.kind == "phone":
            if self.phones.pop(peer.id, None) is None:
                return
            for vid in list(peer.viewers):
                v = self.viewers.get(vid)
                if v and v.watching == peer.id:
                    v.watching = None
            self._broadcast_devices()
        else:
            if self.viewers.pop(peer.id, None) is None:
                return
            self._leave(peer)

    # -- mensajes ----------------------------------------------------------------
    def on_message(self, peer: Peer, text: str) -> None:
        if len(text) > MAX_MESSAGE_CHARS:
            return
        try:
            msg = json.loads(text)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        kind = msg.get("type")
        if peer.kind == "phone":
            self._from_phone(peer, kind, msg)
        else:
            self._from_viewer(peer, kind, msg)

    def _from_phone(self, phone: Peer, kind: Any, msg: dict) -> None:
        if kind == "meta":
            scene = clean_text(msg.get("scene", ""), 80)
            if scene != phone.scene:
                phone.scene = scene
                self._broadcast_devices()
        elif kind == "signal":
            viewer = self.viewers.get(msg.get("to"))
            if viewer and viewer.id in phone.viewers and isinstance(msg.get("data"), dict):
                viewer.send({"type": "signal", "from": phone.id, "data": msg["data"]})

    def _from_viewer(self, viewer: Peer, kind: Any, msg: dict) -> None:
        if kind == "watch":
            phone = self.phones.get(msg.get("device"))
            if not phone:
                return
            self._leave(viewer)
            viewer.watching = phone.id
            phone.viewers.add(viewer.id)
            phone.send({"type": "viewer_join", "viewer": viewer.id})
            self._broadcast_devices()
        elif kind == "unwatch":
            self._leave(viewer)
            self._broadcast_devices()
        elif kind == "signal":
            phone = self.phones.get(viewer.watching) if viewer.watching else None
            if phone and isinstance(msg.get("data"), dict):
                phone.send({"type": "signal", "from": viewer.id, "data": msg["data"]})

    def _leave(self, viewer: Peer) -> None:
        phone = self.phones.get(viewer.watching) if viewer.watching else None
        viewer.watching = None
        if phone and viewer.id in phone.viewers:
            phone.viewers.discard(viewer.id)
            phone.send({"type": "viewer_leave", "viewer": viewer.id})

    # -- lista de celulares ------------------------------------------------------
    def devices(self) -> List[dict]:
        return [{"id": p.id, "name": p.name, "scene": p.scene, "ip": p.ip, "viewers": len(p.viewers)}
                for p in self.phones.values()]

    def _devices_message(self) -> dict:
        return {"type": "devices", "devices": self.devices()}

    def _broadcast_devices(self) -> None:
        msg = self._devices_message()
        for v in self.viewers.values():
            v.send(msg)
