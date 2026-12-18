"""The Sound panel's mixer: Master is the head unit's volume (wpctl on the default output); Music, Narrator
and Calls are kept in Settings and set on every playing stream of that kind (each once, again when the
level changes) - CarPlay / USB / radio music, CarPlay's spoken directions, a Bluetooth phone call; the map's
own voice plays at the Narrator level (pw-play --volume); Hudiy's equalizer and everyone's output are left alone."""
import json, re, subprocess, sys, tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_audio_route as A
T = Path(tempfile.mkdtemp())
def node(i, name, cls, **p):
    return {"id": i, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": name, "media.class": cls, **p}}}
def link(a, b): return {"type": "PipeWire:Interface:Link", "info": {"output-node-id": a, "input-node-id": b}}
OBJS = [node(38, "alsa_output.usb-car", "Audio/Sink"),
        node(47, "hudiy_equalizer_sink", "Audio/Sink", **{"node.link-group": "fc-1", "node.virtual": True}),
        node(48, "output.filter-chain-eq", "Stream/Output/Audio", **{"node.link-group": "fc-1"}),
        node(60, "mpd", "Stream/Output/Audio", **{"application.name": "mpd"}),
        node(61, "hudiy-media", "Stream/Output/Audio", **{"application.name": "hudiy", "media.name": "media"}),
        node(62, "hudiy-speech", "Stream/Output/Audio", **{"application.name": "hudiy", "media.name": "speech"}),
        node(63, "pw-play", "Stream/Output/Audio", **{"application.name": "pw-play"}),
        node(64, "output.hu_all_bluez_output.AA", "Stream/Output/Audio", **{"node.link-group": "hu_all"}),
        node(70, "bluez_input.AA_BB.0", "Audio/Source"),
        node(71, "input.loopback-1-12", "Stream/Input/Audio", **{"node.link-group": "loopback-1-12"}),
        node(72, "output.loopback-1-12", "Stream/Output/Audio", **{"node.link-group": "loopback-1-12"}), link(70, 71),
        node(73, "input.loopback-2-13", "Stream/Input/Audio", **{"node.link-group": "loopback-2-13"}),
        node(74, "output.loopback-2-13", "Stream/Output/Audio", **{"node.link-group": "loopback-2-13", "media.name": "Line in"}),
        node(75, "rtl_fm", "Stream/Output/Audio", **{"application.name": "pw-cat", "media.name": "radio"})]
s = A.Snapshot(OBJS)
kinds = {n["id"]: A.stream_kind(n, s) for n in s.nodes.values()}
assert kinds[60] == kinds[61] == kinds[74] == kinds[75] == "music" and kinds[62] == "narrator" and kinds[72] == "calls", kinds
assert kinds[48] is None and kinds[63] is None and kinds[64] is None and kinds[38] is None and kinds[71] is None, kinds
print("1) streams sorted: music (CarPlay, iPod/USB, radio, line in), narrator (CarPlay's directions), calls (the phone's voice); plumbing left alone")

calls = []
def run(cmd, **kw):
    calls.append(cmd); out = json.dumps(OBJS) if cmd[0] == "pw-dump" else ("Volume: 0.62\n" if cmd[:2] == ["wpctl", "get-volume"] else "")
    return subprocess.CompletedProcess(cmd, 0, out, "")
r = A.Router(T / "r.json", T, wp_conf_dir=T / "wp", run=run, popen=lambda *a, **k: None)
n = r.volumes({"music": 80, "narrator": 100, "calls": 55})
sets = {c[2]: c[3] for c in calls if c[:2] == ["wpctl", "set-volume"]}
assert sets == {"60": "0.80", "61": "0.80", "74": "0.80", "75": "0.80", "62": "1.00", "72": "0.55", "63": "1.00"}, sets
assert n == {"music": 4, "narrator": 1, "calls": 1, "_voice": 1}, n
calls.clear(); r.volumes({"music": 80, "narrator": 100, "calls": 55}); assert not [c for c in calls if c[:2] == ["wpctl", "set-volume"]], "set once"
calls.clear(); r.volumes({"music": 30, "narrator": 100, "calls": 55})
assert sorted(c[2] for c in calls if c[:2] == ["wpctl", "set-volume"]) == ["60", "61", "74", "75"], "the map's voice stays at full"
assert r.master() == 62 and r.master(140) == 100 and ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", "1.00"] in calls and ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "0"] in calls
print("2) each stream set to its channel's level once (and again when it changes); Master on the default output, unmuted")

# outputs: the headphones' own output at 100 % once per connection; everyone's output and the car's at Master
OBJS2 = OBJS + [node(80, "bluez_output.AA_BB.1", "Audio/Sink", **{"api.bluez5.address": "AA:BB"}), node(81, "hu_all", "Audio/Sink"),
                {"type": "PipeWire:Interface:Metadata", "props": {"metadata.name": "default"},
                 "metadata": [{"subject": 0, "key": "default.audio.sink", "value": {"name": "hu_all"}}]}]
vols = {"81": 0.57}
def run2(cmd, **kw):
    calls.append(cmd)
    if cmd[0] == "pw-dump": out = json.dumps(OBJS2)
    elif cmd[:2] == ["wpctl", "get-volume"]: out = f"Volume: {vols.get(cmd[2], 0.31):.2f}\n"
    else: out = ""
    if cmd[:2] == ["wpctl", "set-volume"]: vols[cmd[2]] = float(cmd[3])
    return subprocess.CompletedProcess(cmd, 0, out, "")
r2 = A.Router(T / "r2.json", T, wp_conf_dir=T / "wp", run=run2, popen=lambda *a, **k: None)
calls.clear(); now, before = r2.outputs_level(None, "hudiy_equalizer_sink")
assert (now, before) == (57, None) and ["wpctl", "set-volume", "80", "1.00"] in calls and not any(c[:3] == ["wpctl", "set-volume", "81"] for c in calls)
calls.clear(); r2.outputs_level(70, "hudiy_equalizer_sink")
sets = {c[2]: c[3] for c in calls if c[:2] == ["wpctl", "set-volume"]}
assert sets == {"81": "0.70", "47": "0.70"}, sets                     # (the headphones already at 100 %: once)
vols["81"] = 0.85                                                      # Hudiy's own volume button
assert r2.outputs_level(None, "hudiy_equalizer_sink") == (85, 70), "a change Hudiy made shows up"
br = (ROOT / "bin/hu-bridge.py").read_text()
ms = br[br.index("def master_sync"):br.index("def narrator_cmd")]
assert "abs(now - before) > 1" in ms and "router.outputs_level(saved, car)" in ms and "master_sync(r.get(\"car\"))" in br
print("2b) the headphones' own volume at 100 % per connection, everyone's and the car's output at the saved Master; Hudiy's buttons become the new Master")

br = (ROOT / "bin/hu-bridge.py").read_text()
assert 'voices.gain = (mixer_levels(s)["narrator"] / 100) ** 3' in br and "--volume" not in br and 'add_route("*", "/api/mixer", mixer_api)' in br and "router.volumes(track_levels(mixer_levels(s)))" in br
nav = (ROOT / "apps/nav/nav.js").read_text(); html = (ROOT / "apps/nav/index.html").read_text()
assert 'data-i18n="nav.app_sound"' in html and 'id="mixer"' in html and 'id="btQuickList"' in html
assert all(f"k: '{k}'" in nav for k in ("master", "music", "narrator", "calls")) and "api('/api/mixer', { json: { key: k" in nav
import hu_voice, io, wave, array
buf = io.BytesIO()
with wave.open(buf, "wb") as w: w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(array.array("h", [10000, -20000, 30000, 0]).tobytes())
quiet = hu_voice.scale_wav(buf.getvalue(), 0.25)
with wave.open(io.BytesIO(quiet)) as w: got = array.array("h", w.readframes(4))
assert list(got) == [2500, -5000, 7500, 0] and hu_voice.scale_wav(buf.getvalue(), 1.0) == buf.getvalue()
vo = (ROOT / "bin/hu_voice.py").read_text(); assert "if self.gain < 0.999: data = await loop.run_in_executor(None, scale_wav, data, self.gain)" in vo
print("3) the map's voice: its samples at the Narrator level (WirePlumber can't put an old volume back); the rail's Sound button: the mixer and the Bluetooth devices")
print("mixer: all tests passed")
