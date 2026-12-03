"""
Where the head unit's sound goes when Bluetooth headphones / speakers are connected (Settings > Sound).

  - Everyone hears everything: a combined output ("hu_all", PipeWire's combine-stream module, run as
    a small helper process: `pipewire -c USER_DIR/pw-hu-all.conf`) sends the sound to every connected
    Bluetooth headphone / speaker at once, and to the car's speakers too when they're on. It delays the
    faster outputs to match the slowest (latency-compensate), so the car's speakers and headphones
    don't echo each other. While any Bluetooth output is connected, hu_all is the default output:
    music (MPD), the radio, Hudiy (CarPlay / Android Auto, calls) all go to it.
  - Directions only for the driver: the map's spoken directions, and Hudiy's speech streams (CarPlay /
    Android Auto directions and Siri / Assistant), go only to the driver's output - the car's speakers
    or the driver's headphones - so passengers don't hear them.
  - Nothing connected: everything is as it was (the default output from before, Hudiy's equalizer).

Hudiy's equalizer is a filter in front of the car's output; its own output stream follows the default
output, so while hu_all is the default it's pinned to the device it was playing to (else it would feed
hu_all, which feeds it). The car's output is remembered as the default from before Bluetooth.

The microphone (Settings > Sound > Microphone): Hudiy records from the default source (CarPlay /
Android Auto, Siri, calls). "auto" = the best real microphone (USB first), never a dummy; or one by name.

Talks to PipeWire with pw-dump (what's there), wpctl set-default and pw-metadata target.object (where a
stream goes). What's there comes from ONE long-running `pw-dump --monitor` (PwWatch), which only prints
what changes: the bridge looks again only when an output, a stream, a link or a default changed. (1.2.53
to 1.2.56 ran a full pw-dump every 3 seconds - and every 1.5 s more with Settings > Sound open - a steady
few percent of the Pi's CPU for nothing most of the time.)
"""
import hashlib, json, os, re, subprocess, threading, time
from pathlib import Path
import hu_safe                                  # (bin/hu_safe.py)

ALL = "hu_all"
SPEECH = re.compile(r"speech|guidance|navigation|navi\b|assistant|siri|voice ?command|alert", re.I)
CALL = re.compile(r"\b(call|voice ?call|phone|telephon\w*|sco|hfp|hsp|communication)\b", re.I)
KINDS = ("music", "narrator", "calls")

def stream_kind(n, s):
    """Which mixer channel a playing stream belongs to (the map's Sound panel): "music", "narrator"
    (CarPlay / Android Auto's spoken directions; the map's own voice is pw-play and gets its level from
    the bridge directly), "calls", or None for the plumbing (Hudiy's equalizer, everyone's output, the
    map's voice)."""
    if n["class"] != "Stream/Output/Audio": return None
    if n["app"] == "pw-play" or n["name"] in ("pw-play", ALL) or n["name"].startswith(f"output.{ALL}"): return None
    group = n["group"] or ""
    text = f'{n["media"]} {n["role"]} {n["name"]} {n["app"]} {n["desc"]}'
    if group.startswith("loopback"):                                   # a loopback: a call when it carries a Bluetooth phone's voice
        ins = {x["id"] for x in s.nodes.values() if x["group"] == group and x["id"] != n["id"]}
        if any(s.nodes.get(a, {}).get("name", "").startswith("bluez_input.") for a, b in s.links if b in ins) or CALL.search(text):
            return "calls"
        return "music"
    if group: return None                                              # filter chains (Hudiy's equalizer)
    if CALL.search(text): return "calls"
    if SPEECH.search(text): return "narrator"
    return "music"
CODEC_DELAY = {"sbc": 0.20, "sbc_xq": 0.20, "aac": 0.25, "aptx": 0.20, "aptx_hd": 0.25, "ldac": 0.30, "lc3plus_hr": 0.15,
               "aptx_ll": 0.05, "aptx_ll_duplex": 0.05, "faststream": 0.06, "faststream_duplex": 0.06, "opus_05": 0.10}
LOW_DELAY_CODECS = ["aptx_ll", "aptx_ll_duplex", "faststream", "faststream_duplex", "sbc", "sbc_xq"]

def helper_conf(car=None):
    """The combine-stream helper: every Bluetooth output, plus the car's output when given."""
    rules = ['        { matches = [ { media.class = "Audio/Sink" node.name = "~bluez_output.*" } ] actions = { create-stream = { } } }']
    if car:
        rules.append(f'        {{ matches = [ {{ media.class = "Audio/Sink" node.name = "{car}" }} ] actions = {{ create-stream = {{ }} }} }}')
    return f"""# Made by the head-unit bridge (bin/hu_audio_route.py): everyone's Bluetooth headphones{' and the car' if car else ''}
context.properties = {{ log.level = 2 }}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
  {{ name = libpipewire-module-rt args = {{ nice.level = -11 }} flags = [ ifexists nofail ] }}
  {{ name = libpipewire-module-protocol-native }}
  {{ name = libpipewire-module-client-node }}
  {{ name = libpipewire-module-adapter }}
  {{ name = libpipewire-module-combine-stream
    args = {{
      combine.mode = sink
      node.name = "{ALL}"
      node.description = "Head unit: everyone"
      combine.latency-compensate = true
      combine.props = {{ audio.position = [ FL FR ] }}
      stream.props = {{ }}
      stream.rules = [
{chr(10).join(rules)}
      ]
    }}
  }}
]
"""

def wireplumber_bt_conf(low_delay):
    """Settings > Sound > Low delay: only the Bluetooth codecs that answer fastest (aptX Low Latency,
    FastStream, else SBC) instead of AAC / aptX HD / LDAC, which buffer more."""
    if not low_delay: return "# Bluetooth codecs: PipeWire's default choice (Settings > Sound > Low delay is off)\n"
    return ("# Made by the head-unit bridge: Settings > Sound > Low delay\nmonitor.bluez.properties = {\n"
            f"  bluez5.codecs = [ {' '.join(LOW_DELAY_CODECS)} ]\n}}\n")

class Snapshot:
    def __init__(self, objs):
        self.nodes, self.links, self.meta = {}, [], {}
        for o in objs:
            t = o.get("type", "")
            if t == "PipeWire:Interface:Node":
                p = (o.get("info") or {}).get("props") or {}
                self.nodes[o["id"]] = {"id": o["id"], "name": p.get("node.name", ""), "class": p.get("media.class", ""),
                                       "desc": p.get("node.description") or p.get("node.nick") or p.get("node.name", ""),
                                       "group": p.get("node.link-group"), "app": p.get("application.name", ""),
                                       "media": p.get("media.name", ""), "role": p.get("media.role", ""),
                                       "bt": p.get("api.bluez5.address", ""), "codec": p.get("api.bluez5.codec", ""),
                                       "priority": p.get("priority.session") or 0, "virtual": bool(p.get("node.virtual"))}
            elif t == "PipeWire:Interface:Link":
                i = o.get("info") or {}
                self.links.append((i.get("output-node-id"), i.get("input-node-id")))
            elif t == "PipeWire:Interface:Metadata" and (o.get("props") or {}).get("metadata.name") == "default":
                for m in o.get("metadata") or []:
                    self.meta[(m.get("subject"), m.get("key"))] = m.get("value")
    def sinks(self): return [n for n in self.nodes.values() if n["class"] == "Audio/Sink"]
    def sources(self): return [n for n in self.nodes.values() if n["class"] == "Audio/Source"]
    def by_name(self, name): return next((n for n in self.nodes.values() if n["name"] == name), None)
    def bt_sinks(self): return [n for n in self.sinks() if n["name"].startswith("bluez_output.")]
    def default(self, kind="sink"):
        v = self.meta.get((0, f"default.audio.{kind}"))
        if isinstance(v, str):
            try: v = json.loads(v)
            except ValueError: v = {"name": v}
        return (v or {}).get("name")
    def target(self, node_id):
        return self.meta.get((node_id, "target.object"))
    def linked_to(self, node_id):
        return [self.nodes[b] for a, b in self.links if a == node_id and b in self.nodes]

class PwWatch:
    """PipeWire's objects, kept up to date by one `pw-dump --monitor`: its first answer is everything,
    then only the objects that change (a removed one as {"id": n, "info": null}; the default-metadata
    as just the keys that changed). `changed` is set when something that decides where sound goes
    changed: an output / stream added, removed or renamed, a link, a default or a stream's target."""
    def __init__(self, popen=subprocess.Popen, log=None, cmd=("pw-dump", "--monitor", "--no-colors")):
        self.popen, self.log, self.cmd = popen, log or (lambda *a: None), list(cmd)
        self.objs, self.meta, self.lock = {}, {}, threading.Lock()
        self.changed, self.ready, self.proc, self.stopping = threading.Event(), threading.Event(), None, False
    def start(self):
        threading.Thread(target=self._run, daemon=True, name="pw-watch").start(); return self
    def stop(self):
        self.stopping = True
        if self.proc and self.proc.poll() is None: self.proc.terminate()
    def _run(self):
        while not self.stopping:
            try:
                self.proc = self.popen(self.cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
                buf = []
                for line in self.proc.stdout:
                    buf.append(line)
                    if line.rstrip("\n") == "]":                      # one whole answer (a top-level JSON array)
                        try: self.feed(json.loads("".join(buf)))
                        except ValueError as e: self.log(f"audio: pw-dump: {e}")
                        buf = []
            except OSError as e:
                self.log(f"audio: pw-dump --monitor: {e}")
            self.ready.clear()
            if not self.stopping: time.sleep(5)                     # (PipeWire restarted, e.g. Low delay): again
    def feed(self, items):
        hit = not self.ready.is_set()
        with self.lock:
            for o in items:
                i = o.get("id")
                if o.get("info") is None and "type" not in o:           # removed
                    old = self.objs.pop(i, None); self.meta.pop(i, None)
                    hit = hit or (old or {}).get("type") in ("PipeWire:Interface:Node", "PipeWire:Interface:Link")
                    continue
                t = o.get("type", "")
                if t == "PipeWire:Interface:Metadata":
                    entries = self.meta.setdefault(i, {})
                    for m in o.get("metadata") or []:
                        k = (m.get("subject"), m.get("key"))
                        if m.get("value") is None: entries.pop(k, None)
                        else: entries[k] = m
                    self.objs[i] = {**self.objs.get(i, {}), **{k: v for k, v in o.items() if k != "metadata"}}
                    hit = hit or (o.get("props") or {}).get("metadata.name") == "default" or (self.objs[i].get("props") or {}).get("metadata.name") == "default"
                    continue
                new = i not in self.objs
                self.objs[i] = o
                mask = (o.get("info") or {}).get("change-mask") or []
                if t == "PipeWire:Interface:Link" and new: hit = True
                elif t == "PipeWire:Interface:Node" and (new or "props" in mask): hit = True
        self.ready.set()
        if hit: self.changed.set()
    def objects(self):
        with self.lock:
            return [{**o, "metadata": list(self.meta[i].values())} if i in self.meta else o for i, o in self.objs.items()]

class Router:
    def __init__(self, state_file, conf_dir, wp_conf_dir=None, run=subprocess.run, popen=subprocess.Popen, log=None):
        self.state_file, self.conf_dir = Path(state_file), Path(conf_dir)
        self.wp_conf_dir = Path(wp_conf_dir) if wp_conf_dir else Path.home() / ".config/wireplumber/wireplumber.conf.d"
        self.run, self.popen, self.log = run, popen, log or (lambda *a: None)
        self.helper, self.helper_conf = None, None
        self.voice_target, self.lead = None, 0.0
        self.pinned, self.aimed = {}, {}        # node id -> what we set target.object to
        self.vol_set = {}                       # stream id -> the level we set (the Sound panel's mixer)
        self.sink_set = {}                      # output id -> the level we set (Master and the stages behind it)
        self.watch = None                       # a PwWatch (the bridge starts one): no pw-dump per look
        try: self.state = json.loads(self.state_file.read_text())
        except (OSError, ValueError): self.state = {}

    # -------------------------------------------------------------- PipeWire calls
    def snapshot(self):
        if self.watch and self.watch.ready.is_set(): return Snapshot(self.watch.objects())
        r = self.run(["pw-dump"], capture_output=True, text=True, timeout=15)
        return Snapshot(json.loads(r.stdout or "[]"))
    def _set_default(self, node):
        self.run(["wpctl", "set-default", str(node["id"])], capture_output=True, timeout=10)
    def _aim(self, node_id, name):
        if name is None: self.run(["pw-metadata", "-n", "default", "-d", str(node_id), "target.object"], capture_output=True, timeout=10)
        else: self.run(["pw-metadata", "-n", "default", str(node_id), "target.object", name], capture_output=True, timeout=10)
    def _save(self):
        try: hu_safe.write_atomic(self.state_file, json.dumps(self.state))
        except OSError: pass

    # -------------------------------------------------------------- the helper (hu_all)
    def _helper_up(self, car):
        text = helper_conf(car)
        if self.helper and self.helper.poll() is None and self.helper_conf == text: return False
        self._helper_down()
        path = self.conf_dir / "pw-hu-all.conf"
        if self.helper is None and not self.helper_conf:                  # one left from a bridge that didn't stop cleanly
            self.run(["pkill", "-f", f"pipewire -c {path}"], capture_output=True, timeout=10)
        hu_safe.write_atomic(path, text)
        self.helper = self.popen(["pipewire", "-c", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.helper_conf = text; self.log("audio: everyone's output on" + (f" (+ car: {car})" if car else ""))
        return True
    def _helper_down(self):
        if self.helper and self.helper.poll() is None:
            self.helper.terminate()
            try: self.helper.wait(5)
            except subprocess.TimeoutExpired: self.helper.kill()
            self.log("audio: everyone's output off")
        self.helper = self.helper_conf = None

    # -------------------------------------------------------------- what goes where
    def apply(self, car_too=False, driver="car", mic="auto"):
        """Bring PipeWire in line with Settings (called every few seconds and after a change). Returns a
        summary for Settings."""
        s = self.snapshot()
        bt = s.bt_sinks()
        dflt = s.default("sink")
        if dflt and dflt != ALL and not dflt.startswith("bluez_output.") and dflt != self.state.get("car"):
            self.state["car"] = dflt; self._save()                    # the car's output: the default from before Bluetooth
        car = self.state.get("car") if s.by_name(self.state.get("car") or "") else None
        if not car:
            real = sorted((n for n in s.sinks() if n["name"] != ALL and not n["name"].startswith("bluez_output.")), key=lambda n: -n["priority"])
            car = real[0]["name"] if real else None
        out = {"bt": [n["desc"] for n in bt], "car": car, "everyone": False}
        if not bt:
            self._helper_down()
            if car and dflt != car and (dflt == ALL or (dflt or "").startswith("bluez_output.") or not dflt):
                self._set_default(s.by_name(car))
            for nid in list(self.pinned) + list(self.aimed):
                if nid in s.nodes: self._aim(nid, None)
            self.pinned.clear(); self.aimed.clear(); self.voice_target = None; self.lead = 0.0
        else:
            car_on = car_too or driver == "car"
            self._helper_up(car if car_on else None)
            all_node = s.by_name(ALL)
            if car_node := s.by_name(car or ""):                       # Hudiy's equalizer: its output stays on the car
                for n in s.nodes.values():
                    if n["group"] and n["group"] == car_node["group"] and n["class"] == "Stream/Output/Audio" and n["id"] not in self.pinned:
                        hw = next((x for x in s.linked_to(n["id"]) if x["class"] == "Audio/Sink" and x["name"] != ALL), None)
                        if hw: self._aim(n["id"], hw["name"]); self.pinned[n["id"]] = hw["name"]
            if all_node and dflt != ALL: self._set_default(all_node)
            drv = None
            if driver and driver != "car":                             # the driver's headphones; not connected: the car's speakers
                mac = driver.upper().replace(":", "_")
                drv = next((n["name"] for n in bt if mac in n["name"].upper() or n["bt"].upper() == driver.upper()), None)
            drv = drv or car
            self.voice_target = drv
            for n in s.nodes.values():                                 # CarPlay / Android Auto speech: the driver only
                if n["class"] != "Stream/Output/Audio" or n["id"] in self.pinned or "hudiy" not in (n["app"] + n["name"]).lower(): continue
                if not SPEECH.search(f'{n["media"]} {n["role"]} {n["name"]}'): continue
                if self.aimed.get(n["id"]) != drv: self._aim(n["id"], drv); self.aimed[n["id"]] = drv
            self.lead = max((CODEC_DELAY.get(n["codec"], 0.2) for n in bt), default=0.0)
            out.update(everyone=bool(all_node), driver=drv, lead=self.lead)
        out["mic"] = self._mic(s, mic)
        return out

    def volumes(self, levels):
        """The Sound panel's Music / Narrator / Calls levels (0-100) on every playing stream of that kind;
        each stream set once (and again when its level changes)."""
        s = self.snapshot(); seen = set(); out = {k: 0 for k in KINDS}
        for n in s.nodes.values():
            if n["class"] == "Stream/Output/Audio" and (n["app"] == "pw-play" or n["name"] == "pw-play"):
                kind, levels = "_voice", {**levels, "_voice": 100}      # the map's voice: full here, its level is in its samples
            else:
                kind = stream_kind(n, s)
            if not kind: continue
            seen.add(n["id"]); out[kind] = out.get(kind, 0) + 1
            want = round(max(0, min(100, float(levels.get(kind, 100)))) / 100, 2)
            if self.vol_set.get(n["id"]) != want:
                self.run(["wpctl", "set-volume", str(n["id"]), f"{want:.2f}"], capture_output=True, timeout=10)
                self.vol_set[n["id"]] = want
        for i in list(self.vol_set):
            if i not in seen: del self.vol_set[i]
        return out

    def outputs_level(self, master, car):
        """The volume stages behind Master, the same at every start:
          - each Bluetooth headphone's own output at 100 % once per connection (it comes back at whatever it
            had last - 31 % after one start - so the same Master was far quieter in the earbuds);
          - everyone's output (hu_all) and the car's output both at Master (Hudiy's buttons change only the
            one that's the default at that moment).
        -> (default output's level now, the level set on it before) to tell Hudiy's own buttons apart."""
        s = self.snapshot()
        dflt = s.by_name(s.default("sink") or "")
        now = self._get(dflt["id"]) if dflt else None
        before = self.sink_set.get(dflt["id"]) if dflt else None
        seen = set()
        def setv(node, v):
            seen.add(node["id"])
            if self.sink_set.get(node["id"]) == v: return
            self.run(["wpctl", "set-volume", str(node["id"]), f"{v / 100:.2f}"], capture_output=True, timeout=10)
            self.run(["wpctl", "set-mute", str(node["id"]), "0"], capture_output=True, timeout=10)
            self.sink_set[node["id"]] = v
        for n in s.bt_sinks(): setv(n, 100)
        if master is not None:
            for name in (ALL, car):
                node = s.by_name(name or "")
                if node and node["id"] not in seen: setv(node, int(master))
        for i in list(self.sink_set):
            if i not in s.nodes: del self.sink_set[i]
        return now, before

    def _get(self, node_id):
        r = self.run(["wpctl", "get-volume", str(node_id)], capture_output=True, text=True, timeout=10)
        m = re.search(r"Volume:\s*([0-9.]+)", r.stdout or "")
        return round(float(m.group(1)) * 100) if m else None

    def master(self, value=None):
        """The whole head unit's volume (the default output, as Hudiy's volume buttons): read, or set (0-100)."""
        if value is not None:
            v = max(0, min(100, int(value)))
            self.run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{v / 100:.2f}"], capture_output=True, timeout=10)
            self.run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"], capture_output=True, timeout=10)
            return v
        r = self.run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture_output=True, text=True, timeout=10)
        m = re.search(r"Volume:\s*([0-9.]+)", r.stdout or "")
        return round(float(m.group(1)) * 100) if m else None

    def _mic(self, s, want):
        """Default source: the one asked for, or (auto) the best real microphone; never a dummy."""
        real = [n for n in s.sources() if not re.search(r"dummy|monitor", n["name"], re.I) and n["name"] != ALL]
        rank = lambda n: (0 if "usb" in n["name"].lower() and "mic" in (n["name"] + n["desc"]).lower() else
                          1 if "usb" in n["name"].lower() else 3 if n["name"].startswith("bluez_input.") else 2, -n["priority"])
        pick = s.by_name(want) if want and want != "auto" else None
        if pick not in real: pick = min(real, key=rank) if real else None
        if pick and s.default("source") != pick["name"]: self._set_default(pick)
        return pick and pick["name"]

    def microphones(self):
        s = self.snapshot()
        return [{"name": n["name"], "desc": n["desc"], "bt": n["name"].startswith("bluez_input.")}
                for n in s.sources() if not re.search(r"dummy|monitor", n["name"], re.I)], s.default("source")

    def set_low_delay(self, on):
        """Write the Bluetooth codec choice for WirePlumber; True when it changed (then restart it)."""
        self.wp_conf_dir.mkdir(parents=True, exist_ok=True)
        p = self.wp_conf_dir / "52-headunit-bt.conf"; text = wireplumber_bt_conf(on)
        try:
            if p.read_text() == text: return False
        except OSError: pass
        hu_safe.write_atomic(p, text); return True

    def stop(self):
        self._helper_down()
        if self.watch: self.watch.stop()
