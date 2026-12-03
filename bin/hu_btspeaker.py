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
HFP_AG = "0000111f-0000-1000-8000-00805f9b34fb"       # a phone's hands-free side
AUDIO_ICONS = {"audio-card", "audio-headset", "audio-headphones", "audio-speakers"}
ERRORS = {  # BlueZ error -> a code Settings words for a driver
    "AuthenticationFailed": "pair", "AuthenticationRejected": "pair", "AuthenticationCanceled": "pair",
    "br-connection-create-socket": "busy_other", "Unable to select SEP": "busy_other",   # (before "br-connection")
    "ConnectionAttemptFailed": "answer", "Page Timeout": "answer", "Host is down": "answer",
    "Timeout": "answer", "timed out": "answer", "br-connection": "answer", "DoesNotExist": "gone",
    "NotReady": "bt_off", "AccessDenied": "permission", "Permission denied": "permission",
}

def friendly(msg):
    for k, code in ERRORS.items():
        if k.lower() in str(msg).lower(): return code
    return "other"

def is_audio(d):
    """Can it play sound: a speaker, headphones or a car kit (the Audio Sink profile, or how it calls itself:
    its icon / device class, or for Bluetooth LE its appearance: audio sink, wearable audio, earbuds)."""
    if A2DP_SINK in [u.lower() for u in d.get("UUIDs") or []]: return True
    if (d.get("Icon") or "") in AUDIO_ICONS: return True
    if isinstance(d.get("Appearance"), int) and d["Appearance"] >> 6 in (0x21, 0x25): return True
    cls = d.get("Class") or 0
    return (cls >> 8) & 0x1F == 0x04 and (cls >> 2) & 0x3F not in (0x01, 0x02)   # audio/video, but not a phone headset-only

def is_phone(d):
    """A phone (it offers hands-free calling, calls itself a phone, or its device class is a phone)."""
    if HFP_AG in [u.lower() for u in d.get("UUIDs") or []]: return True
    if (d.get("Icon") or "") == "phone": return True
    return ((d.get("Class") or 0) >> 8) & 0x1F == 0x02

class Speakers:
    def __init__(self, run=subprocess.run, sleep=time.sleep, busctl="busctl", bluetoothctl="bluetoothctl",
                 wpctl="wpctl", pw_dump="pw-dump", jeepney=None):
        self.run, self.sleep = run, sleep
        self.jeepney = busctl == "busctl" if jeepney is None else jeepney     # (a stand-in busctl in tests: use it)
        self.busctl, self.bluetoothctl, self.wpctl, self.pw_dump = busctl, bluetoothctl, wpctl, pw_dump
        self.popen = subprocess.Popen
        self.seen = {}        # address -> {name, audio, at}: found by a scan (BlueZ forgets them soon after it ends)
        self._cache = None

    # -------------------------------------------------------------- BlueZ
    def _bus(self, *args, timeout=30):
        r = self.run([self.busctl, "--json=short", *map(str, args)], capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0: raise RuntimeError((r.stderr or r.stdout).strip() or f"busctl failed ({r.returncode})")
        return json.loads(r.stdout)["data"] if r.stdout.strip() else None

    def _objects(self, fresh=False):
        """Everything BlueZ knows (bin/hu_bluez.py: busctl alone fails once a device nearby advertises
        manufacturer data, as most do after a scan). Kept for a second: Settings and the quick menu ask
        for the adapter and the devices together, every 1.5 s while they're open."""
        now = time.monotonic()
        if not fresh and self._cache and now - self._cache[0] < 1.0: return self._cache[1]
        objs = hu_bluez.managed_objects(self.busctl, self.run, self.bluetoothctl, jeepney=self.jeepney)
        self._cache = (now, objs); return objs

    def devices(self, fresh=False):
        """Every device BlueZ knows: address, name, paired, connected, audio, rssi (when just seen), path."""
        out = []
        for path, ifaces in self._objects(fresh).items():
            d = ifaces.get("org.bluez.Device1")
            if not d: continue
            v = {k: (x or {}).get("data") for k, x in d.items()}
            out.append({"address": v.get("Address") or "", "name": v.get("Alias") or v.get("Name") or v.get("Address") or "",
                        "paired": bool(v.get("Paired")), "connected": bool(v.get("Connected")), "trusted": bool(v.get("Trusted")),
                        "audio": is_audio(v), "phone": is_phone(v), "rssi": v.get("RSSI"), "path": path})
        return out

    def adapter(self):
        """(path, powered) of the Bluetooth adapter, or (None, False) when there's none."""
        for path, ifaces in self._objects().items():
            a = ifaces.get("org.bluez.Adapter1")
            if a: return path, bool((a.get("Powered") or {}).get("data"))
        return None, False

    def speakers(self, everything=False):
        """The paired audio devices, then the ones a recent scan found (also after BlueZ has let go of
        them), strongest signal first. everything=True: any named device the scan found."""
        devs = self.devices(); now = time.time(); have = {d["address"] for d in devs}
        ds = [d for d in devs if (d["audio"] and d["paired"]) or (d["address"] in self.seen and (everything or self.seen[d["address"]]["audio"]))]
        for a, x in self.seen.items():                                    # found, then dropped by BlueZ: still listed for a while
            if a not in have and now - x["at"] < 900 and (everything or x["audio"]):
                ds.append({"address": a, "name": x["name"], "paired": False, "connected": False, "trusted": False,
                           "audio": x["audio"], "rssi": None, "path": None})
        for d in ds:
            x = self.seen.get(d["address"])
            if x and d["rssi"] is None: d["rssi"] = x.get("rssi")
            if x and d["name"].replace("-", ":").upper() == d["address"].upper(): d["name"] = x["name"]   # (no name this moment: the one seen)
        return sorted(ds, key=lambda d: (not d["connected"], not d["paired"], not d["audio"], -(d["rssi"] or -999), d["name"].lower()))

    def _scan(self, seconds, until=None):
        """Scan for `seconds` (bluetoothctl keeps it open), noting every device seen meanwhile: BlueZ only
        shows a device's signal while scanning, and drops unpaired ones ~30 s after. until(devices) -> True
        stops early."""
        p = self.popen([self.bluetoothctl, "--timeout", str(int(seconds)), "scan", "on"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + seconds + 5
        try:
            while True:
                done = p.poll() is not None or time.monotonic() > end
                try: devs = self.devices(fresh=True)
                except Exception: devs = []
                for d in devs:
                    named = d["name"] and d["name"].replace("-", ":").upper() != d["address"].upper()
                    if not d["paired"] and (d["rssi"] is not None or d["address"] in self.seen) and (named or d["audio"]):
                        old = self.seen.get(d["address"], {})
                        self.seen[d["address"]] = {"name": d["name"] if named else old.get("name", d["name"]), "audio": d["audio"] or old.get("audio", False),
                                                   "rssi": d["rssi"] if d["rssi"] is not None else old.get("rssi"), "at": time.time()}
                if done or (until and until(devs)): return devs
                self.sleep(1.5)
        finally:
            if p.poll() is None:
                p.terminate()
                try: p.wait(5)
                except subprocess.TimeoutExpired: p.kill()

    def find(self, seconds=12, everything=False):
        self._scan(seconds)
        return self.speakers(everything)

    def _dev(self, address):
        d = next((d for d in self.devices(fresh=True) if d["address"].upper() == address.upper()), None)
        if not d: raise RuntimeError("org.bluez.Error.DoesNotExist")
        return d

    def connect(self, address, progress=lambda step: None):
        """Pair (if needed), trust, connect the audio profile, wait for its sound output. -> its name.
        One found earlier that BlueZ has let go of meanwhile is looked for again first."""
        try: d = self._dev(address)
        except RuntimeError:
            progress("looking")
            self._scan(20, until=lambda devs: any(x["address"].upper() == address.upper() for x in devs))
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

    def phones(self):
        """The paired phones: address, name, connected."""
        return [{k: d[k] for k in ("address", "name", "connected")} for d in self.devices(fresh=True) if d["phone"] and d["paired"]]

    def reconnect_phone(self, address, progress=lambda step: None, restart=True):
        """The phone's Bluetooth link from scratch: disconnect, connect every profile again (calls, contacts,
        music controls). Still not answering and restart: the head unit's Bluetooth switched off and on
        (headphones reconnect after), then once more. -> True when it's connected."""
        def connect():
            d = self._dev(address)
            try: self._bus("--timeout=30", "call", "org.bluez", d["path"], "org.bluez.Device1", "Connect", timeout=40)
            except RuntimeError as e:
                if "AlreadyConnected" not in str(e) and "InProgress" not in str(e): raise
            for _ in range(10):
                if self._dev(address)["connected"]: return True
                self.sleep(1)
            return False
        d = self._dev(address)
        if d["connected"]:
            progress("disconnecting")
            try: self._bus("call", "org.bluez", d["path"], "org.bluez.Device1", "Disconnect", timeout=20)
            except RuntimeError: pass
            self.sleep(2)
        progress("connecting")
        try:
            if connect(): return True
        except RuntimeError: pass
        if not restart: return False
        progress("restarting")                                    # the head unit's Bluetooth: off and on again
        path, _ = self.adapter()
        if path:
            self._bus("set-property", "org.bluez", path, "org.bluez.Adapter1", "Powered", "b", "false"); self.sleep(2)
            self._bus("set-property", "org.bluez", path, "org.bluez.Adapter1", "Powered", "b", "true"); self.sleep(3)
        progress("connecting")
        return connect()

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
