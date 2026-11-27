"""Where the sound goes with Bluetooth headphones (bin/hu_audio_route.py): everyone hears everything through
one combined output (and the car's speakers too when they're on), Hudiy's equalizer stays on the car,
the directions go only to the driver, the microphone is a real one. PipeWire is a stand-in here; with a
running PipeWire (HU_TEST_PIPEWIRE=1, XDG_RUNTIME_DIR set) part 3 checks the real thing."""
import json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_audio_route as A
T = Path(tempfile.mkdtemp())

def node(i, name, cls, **p):
    return {"id": i, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": name, "media.class": cls, **p}}}
def link(a, b): return {"type": "PipeWire:Interface:Link", "info": {"output-node-id": a, "input-node-id": b}}
def meta(sink, source="alsa_input.usb-mic", extra=()):
    return {"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
            "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": sink}},
                         {"subject": 0, "key": "default.audio.source", "value": {"name": source}}, *extra]}
BASE = [node(38, "alsa_output.usb-car", "Audio/Sink", **{"priority.session": 2000}),
        node(47, "hudiy_equalizer_sink", "Audio/Sink", **{"node.link-group": "fc-1", "node.virtual": True}),
        node(48, "output.filter-chain-eq", "Stream/Output/Audio", **{"node.link-group": "fc-1"}), link(48, 38),
        node(43, "alsa_input.usb-mic", "Audio/Source", **{"node.description": "USB microphone"}),
        node(45, "output.dummy_source", "Audio/Source", **{"priority.session": 3000}),
        node(60, "mpd", "Stream/Output/Audio", **{"application.name": "mpd"}),
        node(61, "hudiy-media", "Stream/Output/Audio", **{"application.name": "hudiy", "media.name": "media"}),
        node(62, "hudiy-speech", "Stream/Output/Audio", **{"application.name": "hudiy", "media.name": "speech"})]
BT = [node(70, "bluez_output.AA_BB_CC_00_11_22.1", "Audio/Sink", **{"api.bluez5.address": "AA:BB:CC:00:11:22", "api.bluez5.codec": "sbc"}),
      node(71, "bluez_output.DE_AD_BE_EF_00_01.1", "Audio/Sink", **{"api.bluez5.address": "DE:AD:BE:EF:00:01", "api.bluez5.codec": "aac"})]

class Fake:
    def __init__(self): self.objs, self.calls, self.procs = [], [], []
    def run(self, cmd, **kw):
        self.calls.append(cmd)
        out = json.dumps(self.objs) if cmd[0] == "pw-dump" else ""
        return subprocess.CompletedProcess(cmd, 0, out, "")
    def popen(self, cmd, **kw):
        class P:
            def __init__(s): s.cmd, s.alive = cmd, True
            def poll(s): return None if s.alive else 0
            def terminate(s): s.alive = False
            def wait(s, t=None): return 0
        p = P(); self.procs.append(p); return p
    def did(self, *prefix): return [c for c in self.calls if c[:len(prefix)] == list(prefix)]

f = Fake(); r = A.Router(T / "route.json", T, wp_conf_dir=T / "wp", run=f.run, popen=f.popen)
# 1) nothing connected: nothing changes (Hudiy's equalizer stays the default); the real microphone, not the dummy
f.objs = BASE + [meta("hudiy_equalizer_sink", source="output.dummy_source")]
o = r.apply()
assert o["car"] == "hudiy_equalizer_sink" and not o["everyone"] and not f.procs and r.voice_target is None, o
assert f.did("wpctl", "set-default") == [["wpctl", "set-default", "43"]] and o["mic"] == "alsa_input.usb-mic", f.calls
# 2) two headphones: everyone's output starts (Bluetooth only), the equalizer's output is pinned to the car's device
f.calls.clear(); f.objs = BASE + BT + [meta("hudiy_equalizer_sink")]
o = r.apply(driver="AA:BB:CC:00:11:22")
conf = (T / "pw-hu-all.conf").read_text()
assert f.procs and f.procs[-1].cmd == ["pipewire", "-c", str(T / "pw-hu-all.conf")] and "~bluez_output.*" in conf and "hudiy_equalizer_sink" not in conf, conf
assert ["pw-metadata", "-n", "default", "48", "target.object", "alsa_output.usb-car"] in f.calls, "the equalizer can't feed the combined output (a loop)"
assert ["pw-metadata", "-n", "default", "62", "target.object", "bluez_output.AA_BB_CC_00_11_22.1"] in f.calls, "Hudiy's speech: the driver only"
assert not any(c[:5] == ["pw-metadata", "-n", "default", "61", "target.object"] for c in f.calls), "Hudiy's media: everyone"
assert r.voice_target == "bluez_output.AA_BB_CC_00_11_22.1" and r.lead == 0.25 and o["driver"] == r.voice_target, (o, r.lead)
# hu_all shows up: it becomes the default
f.calls.clear(); f.objs = BASE + BT + [node(80, "hu_all", "Audio/Sink"), meta("hudiy_equalizer_sink")]
o = r.apply(driver="AA:BB:CC:00:11:22")
assert ["wpctl", "set-default", "80"] in f.calls and o["everyone"] and len(f.procs) == 1, "same settings: the helper isn't restarted"
# the driver listens on the car's speakers: car speakers join everyone's output, the directions go to the car
f.objs = BASE + BT + [node(80, "hu_all", "Audio/Sink"), meta("hu_all")]
o = r.apply(driver="car")
assert len(f.procs) == 2 and not f.procs[0].alive and 'node.name = "hudiy_equalizer_sink"' in (T / "pw-hu-all.conf").read_text()
assert r.voice_target == "hudiy_equalizer_sink" and ["pw-metadata", "-n", "default", "62", "target.object", "hudiy_equalizer_sink"] in f.calls
# the driver's headphones aren't connected: the directions go to the car's speakers
r.apply(driver="11:11:11:11:11:11"); assert r.voice_target == "hudiy_equalizer_sink"
# 3) all disconnected: the helper stops, the equalizer is the default again, pins and aims removed
f.calls.clear(); f.objs = BASE + [meta("hu_all")]
o = r.apply()
assert not f.procs[-1].alive and ["wpctl", "set-default", "47"] in f.calls and r.voice_target is None and r.lead == 0
assert ["pw-metadata", "-n", "default", "-d", "48", "target.object"] in f.calls and ["pw-metadata", "-n", "default", "-d", "62", "target.object"] in f.calls
# a microphone picked by name; one that isn't there: the best real one
f.calls.clear(); f.objs = BASE + [node(44, "alsa_input.usb-BEHRINGER_UCA202", "Audio/Source"), meta("hudiy_equalizer_sink", source="alsa_input.usb-mic")]
assert r.apply(mic="alsa_input.usb-BEHRINGER_UCA202")["mic"] == "alsa_input.usb-BEHRINGER_UCA202" and ["wpctl", "set-default", "44"] in f.calls
assert r.apply(mic="gone")["mic"] == "alsa_input.usb-mic"
mics, cur = r.microphones(); assert [m["name"] for m in mics] == ["alsa_input.usb-mic", "alsa_input.usb-BEHRINGER_UCA202"], mics
# low delay: WirePlumber's codec list (only when it changes)
assert r.set_low_delay(True) and not r.set_low_delay(True) and "aptx_ll" in (T / "wp/52-headunit-bt.conf").read_text()
assert r.set_low_delay(False) and "bluez5.codecs" not in (T / "wp/52-headunit-bt.conf").read_text()
print("1) everyone hears everything (car too when on), the equalizer stays on the car, directions to the driver only, a real microphone, low delay")

# 2) PwWatch: one pw-dump --monitor; looks again only when something that decides where sound goes changed
w = A.PwWatch()
w.feed(BASE + [meta("hudiy_equalizer_sink") | {"id": 34}])
assert w.ready.is_set() and w.changed.is_set() and A.Snapshot(w.objects()).default("sink") == "hudiy_equalizer_sink"
w.changed.clear()
w.feed([{"id": 99, "type": "PipeWire:Interface:Client", "info": {"change-mask": ["props"], "props": {"application.name": "wpctl"}}}, {"id": 99, "info": None}])
assert not w.changed.is_set(), "wpctl / pw-metadata coming and going (our own calls) isn't a change"
w.feed([{"id": 60, "type": "PipeWire:Interface:Node", "info": {"change-mask": ["state"], "state": "running", "props": {"node.name": "mpd", "media.class": "Stream/Output/Audio"}}}])
assert not w.changed.is_set(), "a stream starting / pausing isn't either"
w.feed([node(70, "bluez_output.AA_BB_CC_00_11_22.1", "Audio/Sink")]); assert w.changed.is_set(); w.changed.clear()
w.feed([{"id": 34, "type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"}, "info": None,
         "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "hu_all"}}, {"subject": 62, "key": "target.object", "value": "x"}]}])
s2 = A.Snapshot(w.objects()); assert w.changed.is_set() and s2.default("sink") == "hu_all" and s2.default("source") == "alsa_input.usb-mic" and s2.target(62) == "x"
w.changed.clear(); w.feed([{"id": 34, "type": "PipeWire:Interface:Metadata", "info": None, "metadata": [{"subject": 62, "key": "target.object", "value": None}]}])
assert A.Snapshot(w.objects()).target(62) is None
w.changed.clear(); w.feed([{"id": 70, "info": None}]); assert w.changed.is_set() and 70 not in A.Snapshot(w.objects()).nodes
r2 = A.Router(T / "r2.json", T, run=lambda *a, **k: (_ for _ in ()).throw(AssertionError("no pw-dump while the watch is up")), popen=Fake().popen)
r2.watch = w; assert r2.snapshot().default("sink") == "hu_all"
print("2) one pw-dump --monitor keeps the picture: outputs, streams, links and defaults wake the bridge; its own wpctl calls and play / pause don't")

if os.environ.get("HU_TEST_PIPEWIRE") == "1" and shutil.which("pipewire") and shutil.which("pw-cli"):
    sh = lambda c: subprocess.run(c, shell=True, capture_output=True, text=True)
    for mac in ("AA_BB_CC_00_11_99", "DE_AD_BE_EF_00_99"):
        sh(f'pw-cli create-node adapter "{{ factory.name=support.null-audio-sink node.name=bluez_output.{mac}.1 media.class=Audio/Sink object.linger=true audio.position=[FL FR] }}"')
    live = A.Router(T / "live.json", T, wp_conf_dir=T / "wp2", log=print)
    try:
        live.apply(driver="car"); time.sleep(3); o = live.apply(driver="car"); time.sleep(2)
        s = live.snapshot(); names = {n["name"] for n in s.nodes.values()}
        assert s.default("sink") == "hu_all" and any(n.startswith("output.hu_all_bluez_output") for n in names), (s.default("sink"), names)
        print("3) real PipeWire: everyone's output made and set as the default")
    finally:
        live.stop()
        for n in A.Router(T / "x.json", T).snapshot().nodes.values():          # (the stand-in headphones go again)
            if n["name"].endswith("_99.1"): sh(f"pw-cli destroy {n['id']}")
else:
    print("3) real PipeWire check skipped (HU_TEST_PIPEWIRE=1 with a running PipeWire)")
print("audio route: all tests passed")
