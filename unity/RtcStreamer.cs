// RtcStreamer.cs — emite lo que ve el paciente como VIDEO por WebRTC hacia la consola del psicólogo.
// Unity 6 · Android · paquete oficial "WebRTC" (com.unity.webrtc). SIN PROBAR: no hay Unity en el entorno donde se
// escribió; los nombres de la API pueden variar un poco entre versiones del paquete (ver README).
//
// Cómo funciona:
//   1. Se conecta por WebSocket al servidor de la consola (/api/rtc/phone) y se anuncia con un nombre.
//   2. Cuando el psicólogo elige este celular en la consola, el servidor avisa ("viewer_join") y este script crea la
//      oferta WebRTC. El servidor solo pasa los mensajes de negociación.
//   3. El video (una cámara, la del ojo izquierdo, NO la pantalla dividida) va directo del celular a la ventana de la
//      consola, comprimido (VP8/H.264), sin pasar por el servidor. En la red local no hace falta STUN ni TURN.
//
// Configuración: añade el paquete "WebRTC" (Package Manager > Add package by name > com.unity.webrtc), pon este script en
// un GameObject vacío, arrastra la cámara del ojo izquierdo a "Source Camera" y copia Host / Port / Token del módulo
// "Conexión" de la consola. Usa ESTE script o ScreenStreamer, no los dos a la vez (ambos renderizan una cámara extra).
using System;
using System.Collections;
using System.Collections.Generic;
using System.Net.WebSockets;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Unity.WebRTC;
using UnityEngine;
using UnityEngine.SceneManagement;

[DisallowMultipleComponent]
public class RtcStreamer : MonoBehaviour
{
    [Header("Servidor (PC del laboratorio)")]
    public string host = "192.168.1.50";
    public int port = 8000;
    [Tooltip("El token que muestra el módulo Conexión de la consola.")]
    public string token = "";
    [Tooltip("Cómo aparece este celular en la lista de la consola.")]
    public string deviceName = "";

    [Header("Qué se transmite")]
    [Tooltip("Cámara del ojo izquierdo (o una en la cabeza). No se usa la pantalla dividida completa.")]
    public Camera sourceCamera;
    public int width = 640;
    public int height = 360;
    [Range(5, 30)] public int maxFps = 20;
    [Tooltip("Tope de velocidad del video. 800 kbps basta para 640x360.")]
    public int maxBitrateKbps = 800;
    [Tooltip("Software es lo más compatible. Hardware gasta menos batería, pero no funciona en todos los celulares.")]
    public EncoderType encoder = EncoderType.Software;
    public bool autoStart = true;

    [Serializable] class Cand { public string candidate; public string sdpMid; public int sdpMLineIndex; }
    [Serializable] class SigData { public string type; public string sdp; public Cand candidate = new Cand(); }
    [Serializable] class Msg { public string type; public string viewer; public string from; public string id; public SigData data = new SigData(); }
    [Serializable] class OutSignal { public string type = "signal"; public string to; public SigData data; }
    [Serializable] class OutMeta { public string type = "meta"; public string scene; }

    ClientWebSocket _ws;
    bool _running;
    bool _initialized;
    Camera _mirror;
    VideoStreamTrack _track;
    readonly Dictionary<string, RTCPeerConnection> _pcs = new Dictionary<string, RTCPeerConnection>();
    readonly Dictionary<string, List<Cand>> _pending = new Dictionary<string, List<Cand>>();
    readonly HashSet<string> _remoteSet = new HashSet<string>();
    bool _metaDirty = true;

    bool WsOpen { get { return _ws != null && _ws.State == WebSocketState.Open; } }

    void Start()
    {
        if (sourceCamera == null) { Debug.LogError("[RtcStreamer] Falta asignar Source Camera."); enabled = false; return; }
        if (string.IsNullOrEmpty(deviceName)) deviceName = SystemInfo.deviceModel;

        WebRTC.Initialize(encoder);
        _initialized = true;
        PumpWebRtcIfNeeded();

        var go = new GameObject("RtcMirrorCamera");
        go.transform.SetParent(sourceCamera.transform, false);   // sigue la cabeza sin código extra
        _mirror = go.AddComponent<Camera>();
        _mirror.CopyFrom(sourceCamera);
        _mirror.rect = new Rect(0f, 0f, 1f, 1f);
        _mirror.stereoTargetEye = StereoTargetEyeMask.None;
        _track = _mirror.CaptureStreamTrack(width, height);       // la cámara se dibuja en una textura que WebRTC codifica

        SceneManager.activeSceneChanged += (a, b) => _metaDirty = true;
        _running = autoStart;
        if (_running) StartCoroutine(SignalLoop());
    }

    public void StartStreaming() { if (!_running) { _running = true; StartCoroutine(SignalLoop()); } }
    public void StopStreaming() { _running = false; }

    // Algunas versiones del paquete exigen esta corrutina; en otras ya no existe. Se llama solo si está.
    void PumpWebRtcIfNeeded()
    {
        var m = typeof(WebRTC).GetMethod("Update", BindingFlags.Public | BindingFlags.Static);
        if (m != null && m.GetParameters().Length == 0 && typeof(IEnumerator).IsAssignableFrom(m.ReturnType))
            StartCoroutine((IEnumerator)m.Invoke(null, null));
    }

    // ---- Señalización ------------------------------------------------------------------
    IEnumerator SignalLoop()
    {
        while (_running)
        {
            yield return ConnectSignal();
            if (WsOpen) yield return ReceiveLoop();
            CloseAll();
            if (_running) yield return new WaitForSecondsRealtime(2f);   // el servidor no está: reintenta sin insistir
        }
        CloseAll();
    }

    IEnumerator ConnectSignal()
    {
        CloseWs();
        _ws = new ClientWebSocket();
        if (!string.IsNullOrEmpty(token)) _ws.Options.SetRequestHeader("X-Token", token);
        string url = "ws://" + host + ":" + port + "/api/rtc/phone?name=" + Uri.EscapeDataString(deviceName);
        var cts = new CancellationTokenSource(4000);
        Task connect = null;
        try { connect = _ws.ConnectAsync(new Uri(url), cts.Token); }
        catch (Exception e) { Debug.LogWarning("[RtcStreamer] " + e.Message); }
        if (connect != null) while (!connect.IsCompleted) yield return null;
        cts.Dispose();
        if (!WsOpen) { Debug.LogWarning("[RtcStreamer] No se pudo conectar a " + url); yield break; }
        _metaDirty = true;
        Debug.Log("[RtcStreamer] Anunciado en la consola como \"" + deviceName + "\".");
    }

    IEnumerator ReceiveLoop()
    {
        var buf = new byte[16384];
        var sb = new StringBuilder();
        while (WsOpen && _running)
        {
            if (_metaDirty) { _metaDirty = false; SendJson(JsonUtility.ToJson(new OutMeta { scene = SceneManager.GetActiveScene().name })); }
            var t = _ws.ReceiveAsync(new ArraySegment<byte>(buf), CancellationToken.None);
            while (!t.IsCompleted) yield return null;
            if (t.IsFaulted || t.IsCanceled) yield break;
            var r = t.Result;
            if (r.MessageType == WebSocketMessageType.Close) yield break;
            sb.Append(Encoding.UTF8.GetString(buf, 0, r.Count));
            if (!r.EndOfMessage) continue;
            string text = sb.ToString();
            sb.Length = 0;
            HandleMessage(text);
        }
    }

    void SendJson(string json)
    {
        if (!WsOpen) return;
        try { _ws.SendAsync(new ArraySegment<byte>(Encoding.UTF8.GetBytes(json)), WebSocketMessageType.Text, true, CancellationToken.None); }
        catch (Exception e) { Debug.LogWarning("[RtcStreamer] " + e.Message); }
    }

    void SendSignal(string viewer, SigData data)
    {
        SendJson(JsonUtility.ToJson(new OutSignal { to = viewer, data = data }));
    }

    void HandleMessage(string text)
    {
        Msg m;
        try { m = JsonUtility.FromJson<Msg>(text); } catch (Exception) { return; }
        if (m == null) return;
        switch (m.type)
        {
            case "viewer_join": StartCoroutine(Offer(m.viewer)); break;
            case "viewer_leave": ClosePeer(m.viewer); break;
            case "signal": StartCoroutine(OnSignal(m.from, m.data)); break;
        }
    }

    // ---- WebRTC ------------------------------------------------------------------------
    IEnumerator Offer(string viewer)
    {
        ClosePeer(viewer);
        var cfg = new RTCConfiguration { iceServers = new RTCIceServer[0] };   // red local: sin STUN ni TURN
        var pc = new RTCPeerConnection(ref cfg);
        _pcs[viewer] = pc;
        pc.OnIceCandidate = c =>
        {
            if (c == null || string.IsNullOrEmpty(c.Candidate)) return;
            SendSignal(viewer, new SigData { candidate = new Cand { candidate = c.Candidate, sdpMid = c.SdpMid, sdpMLineIndex = c.SdpMLineIndex ?? 0 } });
        };
        pc.OnConnectionStateChange = s => Debug.Log("[RtcStreamer] " + viewer + ": " + s);

        var sender = pc.AddTrack(_track);
        LimitBitrate(sender);

        var op = pc.CreateOffer();
        yield return op;
        if (op.IsError) { Debug.LogWarning("[RtcStreamer] CreateOffer: " + op.Error.message); ClosePeer(viewer); yield break; }
        var desc = op.Desc;
        var setLocal = pc.SetLocalDescription(ref desc);
        yield return setLocal;
        if (setLocal.IsError) { Debug.LogWarning("[RtcStreamer] SetLocalDescription: " + setLocal.Error.message); ClosePeer(viewer); yield break; }
        SendSignal(viewer, new SigData { type = "offer", sdp = desc.sdp });
    }

    IEnumerator OnSignal(string viewer, SigData d)
    {
        RTCPeerConnection pc;
        if (viewer == null || !_pcs.TryGetValue(viewer, out pc)) yield break;

        if (!string.IsNullOrEmpty(d.sdp))
        {
            var desc = new RTCSessionDescription { type = RTCSdpType.Answer, sdp = d.sdp };
            var op = pc.SetRemoteDescription(ref desc);
            yield return op;
            if (op.IsError) { Debug.LogWarning("[RtcStreamer] SetRemoteDescription: " + op.Error.message); yield break; }
            _remoteSet.Add(viewer);
            List<Cand> queued;
            if (_pending.TryGetValue(viewer, out queued)) { foreach (var c in queued) AddCandidate(pc, c); _pending.Remove(viewer); }
        }
        else if (!string.IsNullOrEmpty(d.candidate != null ? d.candidate.candidate : null))
        {
            if (_remoteSet.Contains(viewer)) AddCandidate(pc, d.candidate);
            else
            {
                List<Cand> list;
                if (!_pending.TryGetValue(viewer, out list)) _pending[viewer] = list = new List<Cand>();
                list.Add(d.candidate);   // llegó antes que la respuesta: se guarda hasta tenerla
            }
        }
    }

    static void AddCandidate(RTCPeerConnection pc, Cand c)
    {
        var init = new RTCIceCandidateInit { candidate = c.candidate, sdpMid = c.sdpMid, sdpMLineIndex = c.sdpMLineIndex };
        try { pc.AddIceCandidate(new RTCIceCandidate(init)); } catch (Exception e) { Debug.LogWarning("[RtcStreamer] ICE: " + e.Message); }
    }

    void LimitBitrate(RTCRtpSender sender)
    {
        try
        {
            var p = sender.GetParameters();
            foreach (var e in p.encodings) { e.maxBitrate = (ulong)maxBitrateKbps * 1000UL; e.maxFramerate = (uint)maxFps; }
            sender.SetParameters(p);
        }
        catch (Exception e) { Debug.LogWarning("[RtcStreamer] No se pudo limitar la velocidad: " + e.Message); }
    }

    // ---- Limpieza ----------------------------------------------------------------------
    void ClosePeer(string viewer)
    {
        if (viewer == null) return;
        RTCPeerConnection pc;
        if (_pcs.TryGetValue(viewer, out pc)) { pc.Close(); pc.Dispose(); _pcs.Remove(viewer); }
        _pending.Remove(viewer);
        _remoteSet.Remove(viewer);
    }

    void CloseAll()
    {
        foreach (var k in new List<string>(_pcs.Keys)) ClosePeer(k);
        CloseWs();
    }

    void CloseWs()
    {
        if (_ws == null) return;
        try { _ws.Abort(); _ws.Dispose(); } catch (Exception) { }
        _ws = null;
    }

    void OnDestroy()
    {
        _running = false;
        CloseAll();
        if (_track != null) { _track.Dispose(); _track = null; }
        if (_mirror != null) Destroy(_mirror.gameObject);
        if (_initialized) WebRTC.Dispose();
    }
}
