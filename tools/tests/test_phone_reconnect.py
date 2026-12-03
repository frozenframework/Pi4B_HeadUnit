"""Reconnect the phone (Sound panel) and bring a dropped phone back by itself (bin/hu_btspeaker.py
reconnect_phone, bin/hu-bridge.py phone_watch): disconnect, connect every profile again; still not answering
after a tap: the head unit's Bluetooth off and on, then once more (never by itself - headphones would drop)."""
import sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_btspeaker as B

assert B.is_phone({"UUIDs": [B.HFP_AG.upper()]}) and B.is_phone({"Icon": "phone"}) and B.is_phone({"Class": 0x5a020c})
assert not B.is_phone({"Class": 0x240404, "UUIDs": [B.A2DP_SINK]})
class S(B.Speakers):
    def __init__(self, answers):
        super().__init__(sleep=lambda s: None); self.calls, self.answers, self.conn = [], list(answers), True
    def _dev(self, a): return {"address": a, "path": "/org/bluez/hci0/dev_X", "connected": self.conn, "name": "Phone"}
    def adapter(self): return "/org/bluez/hci0", True
    def _bus(self, *args, timeout=30):
        self.calls.append(args[-1] if args[-1] in ("Disconnect", "Connect") else args[-2:] if "Powered" in args else args)
        if "Disconnect" in args: self.conn = False
        if "Connect" in args:
            ok = self.answers.pop(0)
            if ok == "error": raise RuntimeError("org.bluez.Error.Failed: br-connection-page-timeout")
            self.conn = ok
s = S([True]); assert s.reconnect_phone("AA") and s.calls == ["Disconnect", "Connect"], s.calls
s = S(["error", True]); steps = []
assert s.reconnect_phone("AA", progress=steps.append) and s.calls == ["Disconnect", "Connect", ("b", "false"), ("b", "true"), "Connect"], s.calls
assert steps == ["disconnecting", "connecting", "restarting", "connecting"], steps
s = S(["error"]); s.conn = False; assert s.reconnect_phone("AA", restart=False) is False and s.calls == ["Connect"], "by itself: no Bluetooth restart"
print("1) Reconnect: disconnect + connect; not answering: Bluetooth off and on, once more; by itself: just connect")

br = (ROOT / "bin/hu-bridge.py").read_text()
w = br[br.index("async def phone_watch"):br.index("async def bt_speaker_watch")]
assert 'if not _phone["was"].get(a): continue' in w and 'restart=False' in w and 'C("PHONE_TRIES", "6")' in w and 'C("PHONE_LOST_S", "45")' in w
assert '"phone"' in br[br.index("async def bt_speaker_api"):br.index("async def mics_api")] and '"phones": phones' in br
nav = (ROOT / "apps/nav/nav.js").read_text(); assert 'data-bt="phone"' in nav and "nav.phone_reconnect" in nav
print("2) a phone that was connected this start and dropped is tried again after 45 s, every 90 s, 6 times; the Sound panel's Reconnect")
assert B.friendly("org.bluez.Error.Failed: br-connection-create-socket") == "busy_other" and B.friendly("br-connection-page-timeout") == "answer"
print("3) a headset still playing from another device (BlueZ can't pick its audio endpoint) gets its own message")
print("phone reconnect: all tests passed")
