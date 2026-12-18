# Pantalla del paciente

Aplicación local para visualizar en un ordenador la cámara que transmite una aplicación Unity Android. La ventana de escritorio se abre sin pestañas ni barra de direcciones mediante Microsoft Edge o Google Chrome.

## Funciones principales

- Ventana propia: doble clic en `PantallaPaciente.exe` (o ejecutar `python desktop.py`).
- Al cerrar la ventana, el servidor se detiene automáticamente.
- Botón **Salir** en el panel: pide confirmación y cierra también la ventana. Solo responde a solicitudes desde el propio ordenador.
- Una sola instancia: si ya está abierta, una segunda ejecución muestra un aviso y no inicia otro servidor.
- Puerto automático: prueba el puerto configurado y los diez siguientes si está ocupado.
- Si no encuentra Edge o Chrome, muestra un mensaje visible antes de iniciar el servidor. En Windows 10/11 normalmente está disponible Microsoft Edge.
- Aviso claro si el celular no se conecta después de unos segundos.
- Dos entregas para Windows: instalador con accesos directos y desinstalación, o carpeta/ZIP portátil.

## Entrega para Windows

### Opción A: instalador

En el PC donde se prepara la aplicación, instala Python 3.11+ e Inno Setup 6. Ejecuta `build_installer.bat`. El proceso instala dependencias en un entorno virtual, ejecuta las pruebas, crea el ejecutable sin consola con PyInstaller y genera el instalador en `installer/Output/`.

El instalador:
- Crea el acceso del Menú Inicio y, si se marca, el del escritorio.
- Añade reglas del Firewall para redes privadas.
- Requiere permisos de administrador.
- Se puede quitar desde **Configuración → Aplicaciones**.

### Opción B: portátil

En el PC donde se prepara la aplicación, instala Python 3.11+ y ejecuta `build_portable.bat`. Se genera `portable/PantallaPaciente-<VERSION>.zip` (la versión se toma del archivo `VERSION`).

En el PC del laboratorio:
1. Descomprime el ZIP en una carpeta.
2. Ejecuta `permitir_firewall.bat` una sola vez y acepta la solicitud de administrador. La regla se limita a redes privadas.
3. Abre `PantallaPaciente/PantallaPaciente.exe`.

No necesita instalación ni Python en el PC donde se ejecuta. Si no se autoriza el Firewall, el celular podría no alcanzar el servidor.

> Los ejecutables creados localmente no están firmados. Windows SmartScreen o el antivirus podrían mostrar una advertencia.

### Requisitos para construir

- Windows 10/11.
- Python 3.11 o superior.
- Para el instalador: Inno Setup 6.
- Para la versión portátil: PowerShell disponible en Windows (se usa para comprimir el ZIP).

## Desarrollo / ejecución desde Python

```bat
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python desktop.py
```

También se puede ejecutar `python desktop.py --share` para iniciar con el acceso de otra PC habilitado. El modo `python desktop.py --no-window` mantiene solo el servidor en primer plano.

## Integración con Unity Android

Los scripts están en `unity/`.

### Opción A: ScreenStreamer (recomendada para empezar)

No requiere paquetes externos.

1. Copia `unity/ScreenStreamer.cs` a `Assets/Scripts/` del proyecto Unity.
2. Crea un GameObject vacío llamado `ScreenShare` y añade el componente `ScreenStreamer`.
3. Arrastra a `Source Camera` la cámara que quieres transmitir. En tu proyecto VR, prueba con `LeftEye` si representa la vista que necesitas.
4. En `Host`, `Port` y `Token`, coloca la IP, puerto y token que muestra el panel de escritorio.
5. Empieza con 640×360, 8–10 FPS y calidad JPEG 50–60; reduce los valores si notas carga en el teléfono.

### Opción B: RtcStreamer

`RtcStreamer.cs` transmite vídeo mediante WebRTC y requiere el paquete `com.unity.webrtc`. La compatibilidad depende de la versión exacta del paquete y Unity; valida primero en un proyecto de prueba. Utiliza `RtcStreamer` en lugar de `ScreenStreamer`, nunca ambos simultáneamente en el mismo teléfono.

## Qué se transmite

Se transmite la imagen de una cámara Unity, no una captura global de la pantalla Android ni una composición estereoscópica completa. Elementos UI en `Screen Space - Overlay` pueden no aparecer en la cámara espejo.

## Red y seguridad

- El PC y el teléfono deben estar en la misma red local.
- El servidor usa HTTP/WS sin TLS; no lo expongas directamente a Internet.
- El token autoriza al teléfono a enviar imagen. El código de acceso compartido es distinto y sirve para que otra PC vea el panel.
- El botón **Salir** solo funciona desde el ordenador que ejecuta la aplicación.

## Estructura

```text
server/                 Servidor y lógica de transmisión
  app.py                Rutas HTTP, WebSocket y API de cierre
  access.py             Control de acceso local/compartido
  screen.py             Recepción y retransmisión JPEG
  signal.py             Señalización WebRTC
  config.py             Token y código persistentes
  static/               Panel web
unity/                  Scripts C# para integrar en Unity
  ScreenStreamer.cs     JPEG por WebSocket con fallback HTTP
  RtcStreamer.cs        Vídeo directo mediante WebRTC
tests/                  Pruebas del servidor y lanzador
 desktop.py             Lanzador de escritorio
 build_installer.bat    Construye el instalador
 build_portable.bat     Construye la carpeta y ZIP portátiles
 permitir_firewall.bat  Autoriza el programa portátil en redes privadas
```

## Limitaciones

- No graba sesiones ni almacena vídeos; el relé JPEG conserva el fotograma más reciente en memoria.
- `RtcStreamer.cs` requiere validación con la versión concreta de `com.unity.webrtc`.
- La compilación de los `.exe` debe realizarse en Windows con las herramientas indicadas; este repositorio incluye los scripts de construcción.
