import importlib.util, os, sys
os.environ["GPIOZERO_PIN_FACTORY"] = "mock"
from gpiozero import Device, DigitalInputDevice, InputDevice, OutputDevice
from gpiozero.pins.mock import MockFactory
Device.pin_factory = MockFactory()
spec = importlib.util.spec_from_file_location("hp", __import__("os").path.join(__import__("os").path.dirname(__file__), "..", "..", "bin", "hu-power.py")); hp = importlib.util.module_from_spec(spec); spec.loader.exec_module(hp)

def rig(delay=60):
    Device.pin_factory.reset()
    acc = DigitalInputDevice(3, pull_up=True); amp = OutputDevice(27, initial_value=False)
    calls = []
    pm = hp.PowerManager({"SHUTDOWN_DELAY": str(delay), "AMP_ON_DELAY": "6"}, acc, None, amp, shutdown=lambda: calls.append("off"), now=0)
    return pm, Device.pin_factory.pin(3), amp, calls

# 1) Bench: key never seen on -> never shuts down
pm, pin, amp, calls = rig(); pin.drive_high()
for t in range(0, 600): pm.tick(t)
assert calls == [] and not pm.armed, "bench must not shut down"
# 2) Key on -> amp after 6 s; key off -> amp off immediately; shutdown at exactly 60 s
pm, pin, amp, calls = rig(); pin.drive_low()
for t in range(0, 6): pm.tick(t); assert not amp.value
pm.tick(6); assert amp.value, "amp should be on after 6 s"
pin.drive_high(); pm.tick(100); assert not amp.value, "amp off at key off"
for t in range(101, 160): pm.tick(t)
assert calls == [], "too early"
pm.tick(160); assert calls == ["off"], calls
pm.tick(170); assert calls == ["off"], "shutdown only once"
# 3) Diesel crank: ACC drops for 4 s during cranking, comes back -> no shutdown, amp re-arms delay
pm, pin, amp, calls = rig(); pin.drive_low()
for t in range(0, 20): pm.tick(t)
pin.drive_high()
for t in range(20, 24): pm.tick(t)
pin.drive_low()
for t in range(24, 200): pm.tick(t)
assert calls == [] and amp.value
# 4) Quick fuel stop: key off 45 s then back on -> countdown cancelled
pin.drive_high()
for t in range(200, 245): pm.tick(t)
pin.drive_low(); pm.tick(245)
pin.drive_high()
for t in range(246, 300): pm.tick(t)
assert calls == [], "countdown must restart after key cycle"
pm.tick(306); assert calls == ["off"]
# 5) Screen-on output (SCREEN_GPIO): on from the start, off at key off, on again at key on; never off on the bench
def srig(conf):
    Device.pin_factory.reset()
    acc = DigitalInputDevice(3, pull_up=True); scr = OutputDevice(18, initial_value=True)
    pm = hp.PowerManager({"SHUTDOWN_DELAY": "60", **conf}, acc, None, None, shutdown=lambda: None, now=0, screen=scr)
    return pm, Device.pin_factory.pin(3), scr
pm, pin, scr = srig({}); pin.drive_high()
for t in range(0, 100): pm.tick(t)
assert scr.value, "bench (key never seen): the screen stays on"
pin.drive_low(); pm.tick(100); assert scr.value
pin.drive_high(); pm.tick(101); assert not scr.value, "key off: screen off"
pin.drive_low(); pm.tick(120); assert scr.value, "key back on: screen on"
pm, pin, scr = srig({"SCREEN_OFF_WITH_KEY": "0"}); pin.drive_low(); pm.tick(0); pin.drive_high(); pm.tick(5)
assert scr.value, "SCREEN_OFF_WITH_KEY=0: on through the countdown"
src = open(spec.origin).read()
assert src.index('C.get("SCREEN_GPIO")') < src.index('"power management disabled (bench mode)"'), "the screen output comes first, bench mode too"
# the dash-light wire: "seen" once it has been on, and kept (bin/hu-dimmer.py goes by the sun until then)
import json, tempfile
from pathlib import Path
td = Path(tempfile.mkdtemp()); Device.pin_factory.reset()
acc = DigitalInputDevice(12, pull_up=False); ill = DigitalInputDevice(13, pull_up=False)
conf = {"SHUTDOWN_DELAY": "60", "ILLUM_SEEN_FILE": str(td / "seen")}
pm = hp.PowerManager(conf, acc, ill, None, shutdown=lambda: None, now=0, state_file=td / "state.json")
pm.tick(1); st = json.loads((td / "state.json").read_text()); assert st["illum_seen"] is False and st["illum"] is False
Device.pin_factory.pin(13).drive_high(); pm.tick(2); st = json.loads((td / "state.json").read_text())
assert st["illum_seen"] and st["illum"] and (td / "seen").exists()
Device.pin_factory.pin(13).drive_low(); pm2 = hp.PowerManager(conf, acc, ill, None, shutdown=lambda: None, now=0, state_file=td / "state.json")
pm2.tick(3); st = json.loads((td / "state.json").read_text()); assert st["illum_seen"] and not st["illum"], "kept across starts"
# 7) The shutdown was asked for but the Pi is still running: asked again every SHUTDOWN_RETRY s while the key stays
#    off (a Pi left on the constant 12 V flattens the battery); key back on: carries on, and the next key-off counts again
pm, pin, amp, calls = rig(); pin.drive_low()
for t in range(0, 10): pm.tick(t)
pin.drive_high()
for t in range(10, 71): pm.tick(t)
assert calls == ["off"]
for t in range(71, 190): pm.tick(t)
assert calls == ["off"], "not again before SHUTDOWN_RETRY (120 s)"
pm.tick(190); assert calls == ["off", "off"], calls
pm.tick(250); assert calls == ["off", "off"]
pin.drive_low(); pm.tick(320)
assert not pm.done and calls == ["off", "off"], "key on again: carries on"
for t in range(321, 400): pm.tick(t)
assert amp.value, "the amp comes back"
pin.drive_high()
for t in range(400, 460): pm.tick(t)
assert calls == ["off", "off"]
pm.tick(460); assert calls == ["off", "off", "off"], "the next key-off counts down again"
# 8) the inputs are read, not watched: a watched pin (DigitalInputDevice) starts lgpio's alert thread, which wakes
#    2000 times a second - 4-6 % of a core on the Miata for nothing (tick() reads them twice a second anyway)
src = open(spec.origin).read(); main_src = "\n".join(l.split("#")[0] for l in src[src.index("def main():"):].splitlines())
assert "DigitalInputDevice" not in main_src and main_src.count("InputDevice(") == 3 and "bounce_time" not in main_src
Device.pin_factory.reset()
key = InputDevice(12, pull_up=False); Device.pin_factory.pin(12).drive_high()
assert key.is_active and key.pin.when_changed is None, "CarPiHAT: high = key on; nothing watching the pin"
diy = InputDevice(3, pull_up=True); Device.pin_factory.pin(3).drive_low()
assert diy.is_active, "DIY optocoupler: low = key on (as before)"
pm = hp.PowerManager({"SHUTDOWN_DELAY": "20"}, key, None, None, shutdown=lambda: calls.append("off"), now=0); calls = []
pm.tick(1); Device.pin_factory.pin(12).drive_low()
for t in range(2, 22): pm.tick(t)
assert calls == [] and pm.armed
pm.tick(22); assert calls == ["off"], "the same countdown with a read-only input"
print("power manager: all 8 scenarios pass (screen-on output, dash-light wire seen, a shutdown that didn't happen, inputs read not watched)")
