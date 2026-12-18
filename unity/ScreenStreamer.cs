// ScreenStreamer.cs
// Envía a la PC del laboratorio lo que ve el paciente, para mostrarlo en la página web.
// Unity 6 · Android. Sin paquetes externos.
//
// Transporte: por defecto una conexión WebSocket abierta (System.Net.WebSockets) por la que se mandan los JPEG como
// mensajes binarios: menos retraso que abrir una petición por fotograma. Si el WebSocket no conecta, el script cae solo
// a HTTP (UnityWebRequest, un POST por fotograma) y reintenta el WebSocket cada 30 s.
//
// Qué se transmite: UNA cámara (la del ojo izquierdo, por ejemplo), NO la pantalla dividida completa.
// El script crea una cámara hija "MirrorCamera" que copia a sourceCamera, la renderiza a mano a una
// RenderTexture pequeña (640x360) pocas veces por segundo y manda el resultado como JPEG.
// Así el visor del psicólogo se ve normal (sin doble imagen) y el celular casi no se resiente.
//
// Configuración en Unity (ver README, sección "Proyección de pantalla"):
//   1. Añade este script a un GameObject vacío y arrastra a "Source Camera" la cámara del ojo izquierdo.
//   2. "Host" = IP de la PC del laboratorio. Player Settings > Other Settings > Configuration:
//        Internet Access = Require   y   Allow downloads over HTTP = Always allowed.
using UnityEngine;
using UnityEngine.Networking;
using UnityEngine.Rendering;
using UnityEngine.SceneManagement;
using System;
using System.Collections;
using System.Net.WebSockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

[DisallowMultipleComponent]
public class ScreenStreamer : MonoBehaviour
{
    [Header("Servidor (PC del laboratorio)")]
    [Tooltip("IP de la PC en la red local, por ejemplo 192.168.1.50")]
    public string host = "192.168.1.50";
    public int port = 8000;
    [Tooltip("Debe coincidir con --token del servidor. Déjalo vacío si no usas token.")]
    public string token = "";

    [Header("Qué se transmite")]
    [Tooltip("Cámara del ojo izquierdo (o una cámara en la cabeza). No se usa la pantalla dividida completa.")]
    public Camera sourceCamera;

    [Header("Calidad (valores bajos = el celular casi no lo nota)")]
    public int width = 640;
    public int height = 360;
    [Range(1f, 20f)] public float fps = 10f;
    [Range(20, 90)] public int jpgQuality = 60;
    [Tooltip("Márcalo si en la web la imagen sale al revés.")]
    public bool flipVertical = false;
    public bool autoStart = true;

    [Header("Transporte")]
    [Tooltip("Conexión WebSocket abierta (menos retraso). Si falla, se usa HTTP automáticamente.")]
    public bool useWebSocket = true;

    RenderTexture _rt;
    Texture2D _tex;
    Camera _mirror;
    string _url;
    string _wsUrl;
    ClientWebSocket _ws;
    bool _wsConnecting;
    int _wsFailures;
    float _nextWsTry;
    bool _wsMetaDirty = true;
    bool _running;
    bool _readbackPending;
    bool _uploading;
    float _nextCapture;
    int _failures;

    void Start()
    {
        if (sourceCamera == null)
        {
            Debug.LogError("[ScreenStreamer] Falta asignar Source Camera.");
            enabled = false;
            return;
        }

        _url = "http://" + host + ":" + port + "/api/screen/frame";
        _wsUrl = "ws://" + host + ":" + port + "/api/screen/ws";
        SceneManager.activeSceneChanged += OnSceneChanged;

        _rt = new RenderTexture(width, height, 24, RenderTextureFormat.ARGB32, RenderTextureReadWrite.sRGB);
        _rt.Create();
        _tex = new Texture2D(width, height, TextureFormat.RGBA32, false);

        var go = new GameObject("MirrorCamera");
        go.transform.SetParent(sourceCamera.transform, false);   // sigue la cabeza sin código extra
        _mirror = go.AddComponent<Camera>();
        _mirror.CopyFrom(sourceCamera);
        _mirror.rect = new Rect(0f, 0f, 1f, 1f);                 // la del ojo suele ser media pantalla
        _mirror.stereoTargetEye = StereoTargetEyeMask.None;
        _mirror.targetTexture = _rt;
        _mirror.enabled = false;                                  // se renderiza solo cuando se pide

        _running = autoStart;
    }

    public void StartStreaming() { _running = true; }
    public void StopStreaming() { _running = false; }

    void Update()
    {
        if (!_running || _readbackPending || _uploading || _wsConnecting) return;   // nunca se acumula trabajo: se salta el fotograma
        if (Time.unscaledTime < _nextCapture) return;
        _nextCapture = Time.unscaledTime + 1f / Mathf.Max(1f, fps);
        Capture();
    }

    void Capture()
    {
        _mirror.Render();

        if (SystemInfo.supportsAsyncGPUReadback)
        {
            // Sin bloquear la GPU: importa en VR, donde un tirón se nota en la cabeza.
            _readbackPending = true;
            AsyncGPUReadback.Request(_rt, 0, TextureFormat.RGBA32, OnReadback);
        }
        else
        {
            var previous = RenderTexture.active;
            RenderTexture.active = _rt;
            _tex.ReadPixels(new Rect(0, 0, width, height), 0, 0);
            _tex.Apply(false);
            RenderTexture.active = previous;
            StartCoroutine(Upload(_tex.EncodeToJPG(jpgQuality)));
        }
    }

    void OnReadback(AsyncGPUReadbackRequest request)
    {
        _readbackPending = false;
        if (request.hasError || _tex == null) return;
        _tex.LoadRawTextureData(request.GetData<byte>());
        _tex.Apply(false);
        StartCoroutine(Upload(_tex.EncodeToJPG(jpgQuality)));
    }

    void OnSceneChanged(Scene a, Scene b) { _wsMetaDirty = true; }

    bool WsOpen { get { return _ws != null && _ws.State == WebSocketState.Open; } }

    IEnumerator Upload(byte[] jpg)
    {
        _uploading = true;
        if (useWebSocket && (WsOpen || Time.unscaledTime >= _nextWsTry))
        {
            if (!WsOpen) yield return ConnectWs();
            if (WsOpen)
            {
                yield return SendWs(jpg);
                _uploading = false;
                yield break;
            }
            // No conectó: se usa HTTP para este fotograma (y los siguientes hasta el próximo intento).
        }
        yield return UploadHttp(jpg);
        _uploading = false;
    }

    IEnumerator ConnectWs()
    {
        _wsConnecting = true;
        CloseWs();
        _ws = new ClientWebSocket();
        if (!string.IsNullOrEmpty(token)) _ws.Options.SetRequestHeader("X-Token", token);
        var cts = new CancellationTokenSource(4000);
        Task connect = null;
        try { connect = _ws.ConnectAsync(new Uri(_wsUrl), cts.Token); }
        catch (Exception e) { Debug.LogWarning("[ScreenStreamer] WebSocket: " + e.Message); }
        if (connect != null)
        {
            while (!connect.IsCompleted) yield return null;
            if (connect.IsFaulted || connect.IsCanceled) connect = null;
        }
        cts.Dispose();
        if (connect == null || !WsOpen)
        {
            _wsFailures++;
            if (_wsFailures == 1)
                Debug.LogWarning("[ScreenStreamer] No se pudo abrir " + _wsUrl + ". Se usa HTTP y se reintenta en 30 s.");
            _nextWsTry = Time.unscaledTime + 30f;
            CloseWs();
        }
        else
        {
            _wsFailures = 0;
            _wsMetaDirty = true;
        }
        _wsConnecting = false;
    }

    IEnumerator SendWs(byte[] jpg)
    {
        Task send = null;
        try
        {
            if (_wsMetaDirty)
            {
                _wsMetaDirty = false;
                string meta = "{\"scene\":\"" + Json(SceneManager.GetActiveScene().name) + "\",\"flip\":" + (flipVertical ? "true" : "false") + "}";
                send = _ws.SendAsync(new ArraySegment<byte>(Encoding.UTF8.GetBytes(meta)), WebSocketMessageType.Text, true, CancellationToken.None);
            }
        }
        catch (Exception) { send = null; }
        if (send != null) while (!send.IsCompleted) yield return null;

        if (WsOpen)
        {
            try { send = _ws.SendAsync(new ArraySegment<byte>(jpg), WebSocketMessageType.Binary, true, CancellationToken.None); }
            catch (Exception) { send = null; }
            if (send != null) while (!send.IsCompleted) yield return null;
        }
        if (send == null || send.IsFaulted || send.IsCanceled || !WsOpen)
        {
            Debug.LogWarning("[ScreenStreamer] Se perdió la conexión WebSocket; se reconecta.");
            CloseWs();
            _nextWsTry = 0f;   // reintenta enseguida; si falla, ConnectWs espera 30 s y entra HTTP
        }
    }

    void CloseWs()
    {
        if (_ws == null) return;
        try { _ws.Abort(); _ws.Dispose(); } catch (Exception) { }
        _ws = null;
    }

    static string Json(string s)
    {
        var sb = new StringBuilder(s.Length);
        foreach (char c in s)
        {
            if (c == '"' || c == '\\') sb.Append('\\').Append(c);
            else if (c >= 32) sb.Append(c);
        }
        return sb.ToString();
    }

    IEnumerator UploadHttp(byte[] jpg)
    {
        using (var req = new UnityWebRequest(_url, UnityWebRequest.kHttpVerbPOST))
        {
            req.uploadHandler = new UploadHandlerRaw(jpg) { contentType = "image/jpeg" };
            req.downloadHandler = new DownloadHandlerBuffer();
            req.timeout = 3;
            if (!string.IsNullOrEmpty(token)) req.SetRequestHeader("X-Token", token);
            req.SetRequestHeader("X-Scene", Ascii(SceneManager.GetActiveScene().name));
            if (flipVertical) req.SetRequestHeader("X-Flip", "1");

            yield return req.SendWebRequest();

            if (req.result == UnityWebRequest.Result.Success)
            {
                _failures = 0;
            }
            else
            {
                _failures++;
                if (_failures == 1 || _failures % 30 == 0)
                    Debug.LogWarning("[ScreenStreamer] No se pudo enviar a " + _url + ": " + req.error);
                // Si el servidor no está, reintenta más despacio (hasta cada 2 s) en vez de insistir a 10 por segundo.
                _nextCapture = Time.unscaledTime + Mathf.Min(2f, 0.2f * _failures);
            }
        }
    }

    // Las cabeceras HTTP deben ser ASCII: un nombre de escena con tilde o ñ no debe romper el envío.
    static string Ascii(string s)
    {
        var sb = new StringBuilder(s.Length);
        foreach (char c in s) sb.Append(c >= 32 && c < 127 ? c : '?');
        return sb.ToString();
    }

    void OnDestroy()
    {
        SceneManager.activeSceneChanged -= OnSceneChanged;
        CloseWs();
        if (_rt != null) { _rt.Release(); Destroy(_rt); }
        if (_tex != null) Destroy(_tex);
        if (_mirror != null) Destroy(_mirror.gameObject);
    }
}
