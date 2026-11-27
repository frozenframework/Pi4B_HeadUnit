"""
A Bluetooth speaker for the head unit's sound (Settings > Sound > Bluetooth speaker).

Any number of headphones / speakers can be connected; where the sound goes then (everyone, the car's
speakers too or not, directions only for the driver) is bin/hu_audio_route.py.

  find     a short Bluetooth scan (bluetoothctl keeps the scan open for its --timeout; BlueZ stops a
           scan the moment the program that asked for it goes away, so a one-off D-Bus call can't);
           speakers / headphones are the devices with the "Audio Sink" profile or an audio icon / class
  connect  pair if needed (most speakers pair with no PIN), trust (so it may reconnect), connect its
           audio profile, wait for its sound output to show up in PipeWire
  disconnect / forget   forget also unpairs
The bridge keeps reconnecting the saved speaker while "Reconnect by itself" is on (bin/hu-bridge.py).

BlueZ is reached on the system bus (the head-unit user is in the bluetooth group): what it knows through
bin/hu_bluez.py, the actions (Pair, Connect, ...) with busctl.
"""
import json, re, subprocess, time
import hu_bluez

A2DP_SINK = "0000110b-0000-1000-8000-00805f9b34fb"
AUDIO_ICONS = {"audio-card", "audio-headset", "audio-headphones", "audio-speakers"}
ERRORS = {  # BlueZ error -> a code Settings words for a driver
    "AuthenticationFailed": "pair", "AuthenticationRejected": "pair", "AuthenticationCanceled": "pair",
    "ConnectionAttemptFailed": "answer", "Page Timeout": "answer", "Host is down": "answer",
    "Timeout": "answer", "timed out": "answer", "br-connection": "answer", "DoesNotExist": "gone",
    "NotReady": "bt_off", "AccessDenied": "permission", "Permission denied": "permission",
}

def friendly(msg):
    for k, code in ERRORS.items():
        if k.lower() in str(msg).lower(): return code
    return "other"

def is_audio(d):
    """Can it play sound: a speaker, headphones or a car kit (the Audio Sink profile, or how it calls itself)."""
    if A2DP_SINK in [u.lower() for u in d.get("UUIDs") or []]: return True
    if (d.get("Icon") or "") in AUDIO_ICONS: return True
    cls = d.get("Class") or 0
    return (cls >> 8) & 0x1F == 0x04 and (cls >> 2) & 0x3F not in (0x01, 0x02)   # audio/video, but not a phone headset-only

class Speakers:
    def __init__(self, run=subprocess.run, sleep=time.sleep, busctl="busctl", bluetoothctl="bluetoothctl",
                 wpctl="wpctl", pw_dump="pw-dump", jeepney=None):
        self.run, self.sleep = run, sleep
        self.jeepney = busctl == "busctl" if jeepney is None else jeepney     # (a stand-in busctl in tests: use it)
        self.busctl, self.bluetoothctl, self.wpctl, self.pw_dump = busctl, bluetoothctl, wpctl, pw_dump

    # -------------------------------------------------------------- BlueZ
    def _bus(self, *args, timeout=30):
        r = self.run([self.busctl, "--json=short", *map(str, args)], capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0: raise RuntimeError((r.stderr or r.stdout).strip() or f"busctl failed ({r.returncode})")
        return json.loads(r.stdout)["data"] if r.stdout.strip() else None

    def _objects(self):
        """Everything BlueZ knows (bin/hu_bluez.py: busctl alone fails once a device nearby advertises
        manufacturer data, as most do after a scan)."""
        return hu_bluez.managed_objects(self.busctl, self.run, self.bluetoothctl, jeepney=self.jeepney)

    def devices(self):
        """Every device BlueZ knows: address, name, paired, connected, audio, rssi (when just seen), path."""
        out = []
        for path, ifaces in self._objects().items():
            d = ifaces.get("org.bluez.Device1")
            if not d: continue
            v = {k: (x or {}).get("data") for k, x in d.items()}
            out.append({"address": v.get("Address") or "", "name": v.get("Alias") or v.get("Name") or v.get("Address") or "",
                        "paired": bool(v.get("Paired")), "connected": bool(v.get("Connected")), "trusted": bool(v.get("Trusted")),
                        "audio": is_audio(v), "rssi": v.get("RSSI"), "path": path})
        return out

    def adapter(self):
        """(path, powered) of the Bluetooth adapter, or (None, False) when there's none."""
        for path, ifaces in self._objects().items():
            a = ifaces.get("org.bluez.Adapter1")
            if a: return path, bool((a.get("Powered") or {}).get("data"))
        return None, False

    def speakers(self):
        """Audio devices: the paired ones first, then the ones just found, strongest signal first."""
        ds = [d for d in self.devices() if d["audio"] and (d["paired"] or d["rssi"] is not None)]
        return sorted(ds, key=lambda d: (not d["connected"], not d["paired"], -(d["rssi"] or -999), d["name"].lower()))

    def find(self, seconds=12):
        self.run([self.bluetoothctl, "--timeout", str(int(seconds)), "scan", "on"], capture_output=True, text=True, timeout=seconds + 15)
        return self.speakers()

    def _dev(self, address):
        d = next((d for d in self.devices() if d["address"].upper() == address.upper()), None)
        if not d: raise RuntimeError("org.bluez.Error.DoesNotExist")
        return d

    def connect(self, address, progress=lambda step: None):
        """Pair (if needed), trust, connect the audio profile, make it the default output. -> its name."""
        d = self._dev(address)
        if not d["paired"]:
            progress("pairing")
            try: self._bus("--timeout=40", "call", "org.bluez", d["path"], "org.bluez.Device1", "Pair", timeout=50)
            except RuntimeError as e:
                if "AlreadyExists" not in str(e): raise
        if not d["trusted"]:
            self._bus("set-property", "org.bluez", d["path"], "org.bluez.Device1", "Trusted", "b", "true")
        if not d["connected"]:
            progress("connecting")
            try: self._bus("--timeout=30", "call", "org.bluez", d["path"], "org.bluez.Device1", "ConnectProfile", "s", A2DP_SINK, timeout=40)
            except RuntimeError as e:
                if "AlreadyConnected" not in str(e) and "InProgress" not in str(e): raise
        progress("sound")
        for _ in range(20):                                   # its sound output shows up a moment after connecting
            if self.sink_for(address): return d["name"]
            self.sleep(0.5)
        raise RuntimeError("no_sink")

    def disconnect(self, address):
        d = self._dev(address)
        if d["connected"]: self._bus("call", "org.bluez", d["path"], "org.bluez.Device1", "Disconnect", timeout=20)

    def forget(self, address):
        try: d = self._dev(address)
        except RuntimeError: d = None
        path, _ = self.adapter()
        if d and path: self._bus("call", "org.bluez", path, "org.bluez.Adapter1", "RemoveDevice", "o", d["path"], timeout=20)

    # -------------------------------------------------------------- PipeWire
    def _sinks(self):
        r = self.run([self.pw_dump], capture_output=True, text=True, timeout=15)
        out = []
        for o in json.loads(r.stdout or "[]"):
            p = ((o.get("info") or {}).get("props") or {})
            if o.get("type") == "PipeWire:Interface:Node" and p.get("media.class") == "Audio/Sink":
                out.append({"id": o["id"], "name": p.get("node.name", ""), "bt": p.get("api.bluez5.address") or "",
                            "priority": p.get("priority.session") or 0})
        return out

    def sink_for(self, address):
        mac = address.upper(); under = mac.replace(":", "_")
        return next((s for s in self._sinks() if s["bt"].upper() == mac or under in s["name"].upper()), None)
