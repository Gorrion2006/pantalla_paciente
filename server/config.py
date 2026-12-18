"""Configuración de Unity Screen Share (se guarda por usuario del sistema)."""
from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Optional


def config_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    d = base / "UnityScreenShare"
    d.mkdir(parents=True, exist_ok=True)
    return d


def load_or_create_token(directory: Optional[Path] = None) -> str:
    """Clave que debe enviar el celular. Se crea una vez (8 caracteres) y se reutiliza en cada arranque."""
    d = directory if directory is not None else config_dir()
    d.mkdir(parents=True, exist_ok=True)
    f = d / "config.json"
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    token = data.get("token")
    if isinstance(token, str) and token.isascii() and token.isalnum() and len(token) >= 6:
        return token
    token = secrets.token_hex(4)
    data["token"] = token
    f.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return token


def _read(d: Path) -> dict:
    try:
        data = json.loads((d / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(d: Path, data: dict) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.json").write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_or_create_access_code(directory: Optional[Path] = None) -> str:
    """Código que piden las otras PCs del laboratorio para abrir la consola en su navegador (modo compartido)."""
    from .access import new_access_code, normalize_code
    d = directory if directory is not None else config_dir()
    data = _read(d)
    code = data.get("access_code")
    if isinstance(code, str) and len(normalize_code(code)) == 8:
        return code
    data["access_code"] = new_access_code()
    _write(d, data)
    return data["access_code"]


def save_access_code(code: str, directory: Optional[Path] = None) -> None:
    d = directory if directory is not None else config_dir()
    data = _read(d)
    data["access_code"] = code
    _write(d, data)
