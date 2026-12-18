"""Arranca el servidor local.

    python run.py                          solo este equipo (127.0.0.1)
    python run.py --lan                    accesible desde la red local (0.0.0.0): necesario para que
                                           el teléfono Android envíe su cámara
    python run.py --lan --token CLAVE      además exige esa clave a la app del celular

El modo --lan expone el panel en la red local. Utilízalo solo en una red de confianza; configura el token para proteger el envío desde Unity.
"""
import argparse
import os

import uvicorn


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lan", action="store_true", help="escuchar en toda la red local")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--token", default=None, help="clave que debe enviar la app del celular (cabecera X-Token)")
    args = ap.parse_args()
    if args.token:
        os.environ["UNITY_SCREEN_TOKEN"] = args.token   # lo lee server.app al importarse
    host = "0.0.0.0" if args.lan else "127.0.0.1"
    print(f"Abre http://127.0.0.1:{args.port} en el navegador")
    if args.lan:
        print(f"Desde otros equipos de la red: http://<IP de esta PC>:{args.port}")
    uvicorn.run("server.app:app", host=host, port=args.port, log_level="info")


if __name__ == "__main__":
    main()
