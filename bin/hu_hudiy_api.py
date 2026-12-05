"""
Tiny client for Hudiy's local API (TCP, Protocol Buffers in length-prefixed frames).
Only what the head unit needs: hello, reverse-camera visibility, dispatching an action, dark mode,
theme colors (SetDarkMode = 37, SetThemeColors = 54 in Hudiy's api/Api.proto), ping/pong.
Frame: <uint32 payload_len><uint32 message_id><uint32 flags=0> + protobuf payload (little-endian),
as in Hudiy's examples/api/python/common/Client.py. Messages are hand-encoded (proto2, api 1.5),
so no generated code or protobuf package is needed.
"""
import socket, struct, threading, time, logging

log = logging.getLogger("hudiy-api")
HELLO_REQUEST, HELLO_RESPONSE, SET_STATUS_SUBSCRIPTIONS, SET_REVERSE_CAMERA_STATUS = 1, 2, 3, 4
PROJECTION_STATUS, MEDIA_STATUS, MEDIA_METADATA = 5, 6, 7
NAVIGATION_STATUS, NAVIGATION_MANEUVER_DETAILS, NAVIGATION_MANEUVER_DISTANCE = 8, 9, 10
PHONE_CONNECTION_STATUS, PHONE_VOICE_CALL_STATUS, CURRENT_MENU_ACTION = 33, 34, 52
REGISTER_AUDIO_FOCUS_RECEIVER_REQUEST, REGISTER_AUDIO_FOCUS_RECEIVER_RESPONSE, AUDIO_FOCUS_CHANGE_REQUEST = 26, 27, 29
FOCUS_DUCK, FOCUS_RELEASE = 3, 4                 # AudioFocusChangeRequest.AudioFocusType ("duck" = for navigation prompts)
CATEGORY_COMMUNICATION = 2
# SetStatusSubscriptions.Subscription
SUB_PROJECTION, SUB_MEDIA, SUB_NAVIGATION, SUB_PHONE, SUB_CURRENT_MENU_ACTION = 1, 2, 3, 5, 7
DISPATCH_ACTION, PING, PONG, BYEBYE = 43, 47, 48, 49
API_MAJOR, API_MINOR = 1, 5

def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F; n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n: return bytes(out)

def _field_bytes(num, data):
    return _varint((num << 3) | 2) + _varint(len(data)) + data

def _field_varint(num, v):
    return _varint(num << 3) + _varint(v)

def hello_request(name):
    version = _field_varint(1, API_MAJOR) + _field_varint(2, API_MINOR)
    return _field_bytes(1, name.encode()) + _field_bytes(2, version)

def status_subscriptions(subs):
    """SetStatusSubscriptions: the full list every time (repeated enum, field 1)."""
    return b"".join(_field_varint(1, s) for s in subs)

def decode(buf):
    """Minimal protobuf decoder: {field number: [values]}; varints as int, length-delimited as bytes."""
    out, i = {}, 0
    def varint():
        nonlocal i
        shift = n = 0
        while True:
            b = buf[i]; i += 1
            n |= (b & 0x7F) << shift; shift += 7
            if not b & 0x80: return n
    while i < len(buf):
        key = varint(); num, wt = key >> 3, key & 7
        if wt == 0: v = varint()
        elif wt == 2:
            n = varint(); v = bytes(buf[i:i + n]); i += n
        elif wt == 1: v = buf[i:i + 8]; i += 8
        elif wt == 5: v = buf[i:i + 4]; i += 4
        else: raise ValueError("unsupported wire type %d" % wt)
        out.setdefault(num, []).append(v)
    return out

def reverse_camera_status(visible):
    return _field_varint(1, 1 if visible else 0)

def register_audio_focus(name, category=CATEGORY_COMMUNICATION, duck_priority=100):
    return _field_bytes(1, name.encode()) + _field_varint(2, category) + _field_varint(3, duck_priority)

def audio_focus_change(receiver_id, focus_type):
    return _field_varint(1, receiver_id) + _field_varint(2, focus_type)

def dispatch_action(action):
    return _field_bytes(1, action.encode())

def set_dark_mode(enabled):
    return _field_varint(1, 1 if enabled else 0)

def set_theme_colors(dark_color, light_color):
    return _field_bytes(1, dark_color.encode()) + _field_bytes(2, light_color.encode())

def api_port(default=44405):
    """Hudiy's API port from its config (api.tcpEndpointPort) when set there, else the default."""
    import json, os
    from pathlib import Path
    try:
        cfg = json.loads((Path.home() / ".hudiy" / "share" / "config" / "main_configuration.json").read_text())
        return int(cfg.get("api", {}).get("tcpEndpointPort") or os.environ.get("HUDIY_API_PORT") or default)
    except (OSError, ValueError, AttributeError, TypeError):
        return int(os.environ.get("HUDIY_API_PORT") or default)

def hello_ok(payload):
    """HelloResponse.result (field 3): 1 = OK."""
    try: return decode(payload).get(3, [0])[0] == 1
    except Exception: return False

def _recv_frame(s):
    head = b""
    while len(head) < 12:
        c = s.recv(12 - len(head))
        if not c: raise ConnectionError("closed")
        head += c
    size, mid, _ = struct.unpack("<III", head)
    body = b""
    while len(body) < size:
        c = s.recv(size - len(body))
        if not c: raise ConnectionError("closed")
        body += c
    return mid, body

def send_once(name, messages, host="127.0.0.1", port=None, timeout=3):
    """Connect, say hello, WAIT for Hudiy's hello response (it ignores anything sent before that),
    send [(message_id, payload), ...], close. True only if Hudiy accepted the connection."""
    try:
        with socket.create_connection((host, port or api_port()), timeout=timeout) as s:
            s.sendall(frame(HELLO_REQUEST, hello_request(name)))
            deadline = time.monotonic() + timeout
            while True:
                if time.monotonic() > deadline: return False
                mid, body = _recv_frame(s)
                if mid == PING: s.sendall(frame(PONG))
                elif mid == HELLO_RESPONSE:
                    if not hello_ok(body): log.warning("Hudiy refused the API hello (version?)"); return False
                    break
            for mid, payload in messages:
                s.sendall(frame(mid, payload))
            time.sleep(0.3)
            s.sendall(frame(BYEBYE))
        return True
    except (OSError, ConnectionError, struct.error):
        return False

def frame(msg_id, payload=b""):
    return struct.pack("<III", len(payload), msg_id, 0) + payload

class HudiyLink:
    """Keeps one connection open (Hudiy may start after us, or restart), answers pings, and
    re-sends the last reverse-camera state after every reconnect. With subscriptions + on_message it
    also receives Hudiy's status messages (projection, media, navigation, phone ...)."""
    def __init__(self, name="headunit", host="127.0.0.1", port=44405, subscriptions=(), on_message=None, on_connect=None,
                 audio_focus=None):
        """audio_focus=(name, category, duck_priority): register as an audio source so duck()/release()
        can lower other audio (music, CarPlay) while we speak."""
        self.name, self.host, self.port = name, host, port
        self.audio_focus, self.focus_id = audio_focus, None
        self.subscriptions, self.on_message, self.on_connect = list(subscriptions), on_message, on_connect
        self.sock = None; self.ready = False; self.lock = threading.Lock(); self.reverse = None; self.pending = []
        threading.Thread(target=self._loop, daemon=True).start()

    def set_reverse(self, visible):
        self.reverse = bool(visible)
        self._send(SET_REVERSE_CAMERA_STATUS, reverse_camera_status(self.reverse))

    def duck(self):
        """Ask Hudiy to lower other audio while a voice prompt plays (navigation-prompt focus)."""
        return self.focus_id is not None and self._send(AUDIO_FOCUS_CHANGE_REQUEST, audio_focus_change(self.focus_id, FOCUS_DUCK))

    def release(self):
        return self.focus_id is not None and self._send(AUDIO_FOCUS_CHANGE_REQUEST, audio_focus_change(self.focus_id, FOCUS_RELEASE))

    def action(self, name):
        if not self.ready:                         # not connected yet: send it once Hudiy says hello back
            self.pending = (self.pending + [name])[-3:]; return False
        return self._send(DISPATCH_ACTION, dispatch_action(name))

    def _send(self, msg_id, payload, before_hello=False):
        with self.lock:
            if not self.sock or not (self.ready or before_hello): return False
            try:
                self.sock.sendall(frame(msg_id, payload)); return True
            except OSError:
                self._drop(); return False

    def _drop(self):
        try: self.sock.close()
        except Exception: pass
        self.sock = None; self.ready = False

    def _recv_exact(self, s, n):
        data = b""
        while len(data) < n:
            chunk = s.recv(n - len(data))
            if not chunk: raise ConnectionError("closed")
            data += chunk
        return data

    def _loop(self):
        while True:
            try:
                s = socket.create_connection((self.host, self.port), timeout=5)
                s.settimeout(None)
                s.sendall(frame(HELLO_REQUEST, hello_request(self.name)))
                with self.lock: self.sock = s; self.ready = False
                while True:
                    size, mid, _ = struct.unpack("<III", self._recv_exact(s, 12))
                    payload = self._recv_exact(s, size) if size else b""
                    if mid == HELLO_RESPONSE:
                        # Hudiy only listens after its hello response: now set everything up
                        if not hello_ok(payload):
                            log.warning("Hudiy refused the API hello"); raise ConnectionError("hello refused")
                        with self.lock: self.ready = True
                        log.info("connected to Hudiy API")
                        if self.reverse is not None:
                            self.set_reverse(self.reverse)
                        if self.subscriptions:
                            self._send(SET_STATUS_SUBSCRIPTIONS, status_subscriptions(self.subscriptions))
                        if self.audio_focus:
                            self.focus_id = None
                            self._send(REGISTER_AUDIO_FOCUS_RECEIVER_REQUEST, register_audio_focus(*self.audio_focus))
                        for a in self.pending: self._send(DISPATCH_ACTION, dispatch_action(a))
                        self.pending = []
                        if self.on_connect:
                            self.on_connect()
                    elif mid == PING:
                        self._send(PONG, b"", before_hello=True)
                    elif mid == REGISTER_AUDIO_FOCUS_RECEIVER_RESPONSE:
                        f = decode(payload)
                        if f.get(1, [0])[0] == 1 and f.get(2): self.focus_id = f[2][0]
                        else: log.info("Hudiy didn't give us an audio focus receiver; speech won't lower music")
                    elif mid == BYEBYE:
                        raise ConnectionError("bye")
                    elif self.on_message:
                        try: self.on_message(mid, payload)
                        except Exception as e: log.warning("Hudiy message %d: %s", mid, e)
            except (OSError, ConnectionError, struct.error):
                with self.lock: self._drop()
                time.sleep(3)
