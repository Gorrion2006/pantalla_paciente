"""Pantalla del paciente — aplicación de escritorio.

    python desktop.py                 abre el visor en su propia ventana
    python desktop.py --share         arranca ya compartida: otras PC del laboratorio la abren en su navegador con un código
    python desktop.py --no-window     solo el servidor, sin ventana (Ctrl+C para cerrar)

Qué hace: arranca el servidor local y abre una ventana propia (Microsoft Edge o Google Chrome en «modo
aplicación»: sin barra de direcciones ni pestañas) con un perfil aparte, para no mezclarse con tu navegador.
Al cerrar la ventana se detiene el servidor de transmisión.

Seguridad: el servidor escucha en la red solo para que el teléfono Android envíe su imagen (con un token
que se genera la primera vez y se guarda). El visor solo responde a esta PC, salvo que se
active «Compartir visor»: entonces otras PCs entran desde su navegador con un código de acceso.
"""
from __future__ import annotations

import argparse
import importlib.util
import logging
import logging.handlers
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, List, Optional, Sequence

from server.app import create_app
from server.config import config_dir, load_or_create_access_code, load_or_create_token

APP_TITLE = "Pantalla del paciente"
DEFAULT_PORT = 8000
LOCK_PORT = 47831     # puerto local que solo sirve para saber si la consola ya está abierta
PORT_TRIES = 11


# -- Ventana ------------------------------------------------------------------------
def browser_candidates() -> List[str]:
    """Navegadores basados en Chromium donde buscar, en orden de preferencia (Edge viene con Windows)."""
    if sys.platform.startswith("win"):
        roots = [os.environ.get(k) for k in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")]
        rels = [r"Microsoft\Edge\Application\msedge.exe", r"Google\Chrome\Application\chrome.exe"]
        return [os.path.join(r, rel) for rel in rels for r in roots if r]
    if sys.platform == "darwin":
        return ["/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
                "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                "/Applications/Chromium.app/Contents/MacOS/Chromium"]
    return ["microsoft-edge", "google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]


def find_browser(candidates: Optional[Sequence[str]] = None, exists: Callable[[str], bool] = os.path.isfile,
                 which: Callable[[str], Optional[str]] = shutil.which) -> Optional[str]:
    for c in (candidates if candidates is not None else browser_candidates()):
        if os.path.isabs(c):
            if exists(c):
                return c
        else:
            found = which(c)
            if found:
                return found
    return None


def window_command(browser: str, url: str, profile_dir: Path, extra: Sequence[str] = ()) -> List[str]:
    """Con un perfil propio (--user-data-dir) el navegador arranca un proceso nuevo y podemos saber cuándo se cierra."""
    # WebRtcHideLocalIpsWithMdns: sin esto Chromium oculta su IP local tras un nombre .local y el celular puede no
    # encontrar la PC para el video WebRTC.
    return [browser, f"--app={url}", f"--user-data-dir={profile_dir}", "--no-first-run",
            "--no-default-browser-check", "--disable-background-mode", "--window-size=1360,860",
            "--disable-features=WebRtcHideLocalIpsWithMdns", *extra]


# -- Servidor -----------------------------------------------------------------------
def port_free(port: int, host: str = "0.0.0.0") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if os.name != "nt":
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
    return True


def pick_port(start: int, tries: int = PORT_TRIES, is_free: Callable[[int], bool] = port_free) -> Optional[int]:
    for p in range(start, start + tries):
        if is_free(p):
            return p
    return None


def ws_available() -> bool:
    return bool(importlib.util.find_spec("websockets") or importlib.util.find_spec("wsproto"))


class ServerThread:
    """uvicorn en un hilo, para poder cerrarlo limpiamente cuando se cierra la ventana."""

    def __init__(self, asgi_app, host: str, port: int) -> None:
        import uvicorn
        # http/loop explícitos: así el programa empaquetado no depende de módulos opcionales cargados "a dedo"
        config = uvicorn.Config(asgi_app, host=host, port=port, log_level="warning", log_config=None,
                                access_log=False, proxy_headers=False,   # sin proxy: la dirección del cliente es la real
                                http="h11", loop="asyncio")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, name="servidor", daemon=True)

    def start(self, timeout: float = 15.0) -> None:
        self.thread.start()
        t0 = time.monotonic()
        while not self.server.started:
            if not self.thread.is_alive():
                raise RuntimeError("El servidor no pudo arrancar. Los detalles están en unityscreenshare.log.")
            if time.monotonic() - t0 > timeout:
                raise RuntimeError("El servidor tardó demasiado en arrancar.")
            time.sleep(0.05)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=8)


def acquire_single_instance(port: int = LOCK_PORT) -> Optional[socket.socket]:
    """Evita abrir dos consolas a la vez (se pelearían por el puerto del servidor). None si ya hay una abierta."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", port))
    except OSError:
        s.close()
        return None
    return s


# -- Avisos -------------------------------------------------------------------------
def show_error(message: str) -> None:
    print(message, file=sys.stderr)
    try:   # sin consola (pythonw / .exe) el único aviso visible es un cuadro de diálogo
        import tkinter
        from tkinter import messagebox
        root = tkinter.Tk()
        root.withdraw()
        messagebox.showerror(APP_TITLE, message)
        root.destroy()
    except Exception:
        pass


# -- Programa -----------------------------------------------------------------------
def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help="puerto inicial (si está ocupado prueba los siguientes)")
    ap.add_argument("--share", action="store_true", help="arranca ya compartida: otras PC del laboratorio entran con un código de acceso")
    ap.add_argument("--token", default=None, help="clave del celular (por defecto la guardada, o una nueva)")
    ap.add_argument("--no-window", action="store_true", help="solo el servidor, sin abrir la ventana")
    ap.add_argument("--browser", default=None, help="ruta de Edge/Chrome si no se encuentra solo")
    ap.add_argument("--browser-arg", action="append", default=[], help="argumento extra para el navegador")
    return ap.parse_args(argv)


def run(args: argparse.Namespace, *, find: Optional[Callable[[], Optional[str]]] = None,
        launch: Optional[Callable[[List[str]], "subprocess.Popen"]] = None,
        notify: Optional[Callable[[str], None]] = None, require_ws: bool = True,
        config_directory: Optional[Path] = None,
        pick: Optional[Callable[[int], Optional[int]]] = None) -> int:
    notify = notify or show_error
    find = find or find_browser
    launch = launch or subprocess.Popen
    pick = pick or pick_port
    cfg = Path(config_directory) if config_directory else config_dir()

    if require_ws and not ws_available():
        notify("Falta una librería WebSocket para el servidor.\nEjecuta:  pip install -r requirements.txt")
        return 2
    token = args.token or load_or_create_token(cfg)
    port = pick(args.port)
    if port is None:
        notify(f"No hay puertos libres entre {args.port} y {args.port + PORT_TRIES - 1}.\n"
               "Cierra otra copia de Pantalla del paciente e inténtalo de nuevo.")
        return 2
    browser = None
    if not args.no_window:   # se busca antes de arrancar nada
        browser = args.browser or find()
        if not browser:
            notify("No se encontró Microsoft Edge ni Google Chrome para abrir la ventana.\n"
                   "Instala uno de los dos, o ejecuta  python desktop.py --no-window  y abre "
                   f"http://127.0.0.1:{port}/ en tu navegador.")
            return 2

    shutdown_event = threading.Event()
    app = create_app(token=token, local_only=True, access_code=load_or_create_access_code(cfg),
                     shared=args.share, config_directory=cfg, shutdown_event=shutdown_event)
    server = ServerThread(app, "0.0.0.0", port)
    try:
        server.start()
    except RuntimeError as e:
        notify(str(e))
        return 2
    url = f"http://127.0.0.1:{port}/"
    logging.getLogger("consola").info("Servidor en %s (puerto %s, compartido=%s)", url, port, args.share)
    code = 0
    try:
        if args.no_window:
            print(f"{APP_TITLE}: {url}   (Ctrl+C para cerrar)")
            while True:
                time.sleep(1)
        else:
            proc = launch(window_command(browser, url, cfg / "perfil-ventana", args.browser_arg))
            # El perfil exclusivo hace que este proceso corresponda a nuestra ventana de aplicación.
            # También comprobamos el evento de salida solicitado desde el botón de la página.
            while proc.poll() is None:
                if shutdown_event.wait(0.2):
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    break
    except KeyboardInterrupt:
        pass
    except OSError as e:
        notify(f"No se pudo abrir la ventana: {e}")
        code = 2
    finally:
        server.stop()
    return code


def main(argv: Optional[Sequence[str]] = None) -> int:
    if sys.stdout is None:   # .exe sin consola o pythonw: sin esto cualquier print() falla
        sys.stdout = open(os.devnull, "w")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w")
    args = parse_args(argv)
    guard = acquire_single_instance()
    if guard is None:
        show_error("Pantalla del paciente ya está abierta.")
        return 0
    log_file = config_dir() / "unityscreenshare.log"
    logging.basicConfig(
        handlers=[logging.handlers.RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8")],
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        return run(args)
    except Exception as e:
        logging.getLogger("consola").exception("Error inesperado")
        show_error(f"Error inesperado: {type(e).__name__}: {e}\n\nLos detalles están en:\n{log_file}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
