# Integración de los scripts en Unity

Hay dos métodos alternativos para compartir la vista de una cámara de Unity Android:

- `ScreenStreamer.cs`: JPEG por WebSocket con fallback HTTP. No requiere paquete Unity externo.
- `RtcStreamer.cs`: vídeo WebRTC directo. Requiere `com.unity.webrtc` y validar la compatibilidad de la versión.

**No añadas ambos componentes al mismo tiempo.** Ambos crean una cámara espejo adicional.

## Configuración común

1. Copia el `.cs` elegido a `Assets/Scripts/`.
2. Crea un GameObject vacío `ScreenShare` y añade el componente.
3. Asigna `Source Camera` a la cámara que represente la vista que quieres compartir (por ejemplo, `LeftEye`).
4. Copia del panel del servidor la IP, el puerto y el token.
5. Compila para Android y conecta el móvil y el PC a la misma red local.

Para la primera prueba utiliza `ScreenStreamer`: 640×360, 8–10 FPS y JPEG 50–60. Ajusta la calidad solo después de comprobar estabilidad y rendimiento en el teléfono real.

La transmisión muestra una cámara, no toda la pantalla del teléfono ni ambas vistas estereoscópicas. La UI `Screen Space - Overlay` puede no aparecer en la cámara espejo.
