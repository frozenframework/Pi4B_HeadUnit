"""What BlueZ knows (bin/hu_bluez.py), on a private D-Bus with a stand-in org.bluez whose device advertises
manufacturer data (a{qv}): busctl --json can't answer that (the Miata 1.2.54: 'Bluetooth isn't
available' after Find devices); jeepney can, and the bluetoothctl fallback reads the same devices."""
import importlib.util, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "bin"))
import hu_bluez as B
T = Path(tempfile.mkdtemp())

v = {"Address": ("s", "AA:BB"), "UUIDs": ("as", ["x"]), "ManufacturerData": ("a{qv}", {76: ("ay", b"\x10\x05")}), "RSSI": ("n", -60)}
assert {k: B._plain(x) for k, x in v.items()} == {"Address": "AA:BB", "UUIDs": ["x"], "ManufacturerData": {"76": [16, 5]}, "RSSI": -60}
print("1) D-Bus values made plain: variants unwrapped, number keys as text, bytes as numbers")

if not (shutil.which("dbus-daemon") and importlib.util.find_spec("jeepney")):
    print("2) skipped (needs dbus-daemon and jeepney)"); print("bluez: all tests passed"); sys.exit(0)
addr = f"unix:path={T}/bus"
d = subprocess.Popen(["dbus-daemon", "--session", "--nofork", f"--address={addr}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
SERVER = r'''
import sys
from jeepney import new_method_return, MessageType
from jeepney.io.blocking import open_dbus_connection
from jeepney.bus_messages import message_bus
conn = open_dbus_connection(bus=sys.argv[1]); conn.send_and_get_reply(message_bus.RequestName("org.bluez"))
objs = {"/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": ("b", True)}},
        "/org/bluez/hci0/dev_AA_BB_CC_00_11_22": {"org.bluez.Device1": {"Address": ("s", "AA:BB:CC:00:11:22"), "Alias": ("s", "JBL Flip 6"),
            "Paired": ("b", False), "Connected": ("b", False), "RSSI": ("n", -58), "UUIDs": ("as", ["0000110b-0000-1000-8000-00805f9b34fb"]),
            "ManufacturerData": ("a{qv}", {87: ("ay", b"\x01\x02")})}}}
print("ready", flush=True)
while True:
    m = conn.receive()
    if m.header.message_type == MessageType.method_call: conn.send(new_method_return(m, "a{oa{sa{sv}}}", (objs,)))
'''
for _ in range(50):
    if (T / "bus").exists(): break
    time.sleep(0.1)
srv = subprocess.Popen([sys.executable, "-c", SERVER, addr], stdout=subprocess.PIPE, text=True)
try:
    assert srv.stdout.readline().strip() == "ready"
    o = B.via_jeepney(bus=addr)
    dev = o["/org/bluez/hci0/dev_AA_BB_CC_00_11_22"]["org.bluez.Device1"]
    assert dev["Alias"]["data"] == "JBL Flip 6" and dev["ManufacturerData"]["data"] == {"87": [1, 2]} and o["/org/bluez/hci0"]["org.bluez.Adapter1"]["Powered"]["data"] is True
    if shutil.which("busctl"):
        r = subprocess.run(["busctl", f"--address={addr}", "--json=short", "call", "org.bluez", "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"],
                           capture_output=True, text=True, timeout=10)
        assert r.returncode != 0, "busctl --json now copes with a{qv}? then the jeepney route is just a spare"
        print("2) busctl --json fails on manufacturer data (the bug); jeepney reads it all")
    else:
        print("2) jeepney reads manufacturer data (busctl not here to show the bug)")
finally:
    srv.kill(); d.kill()
print("bluez: all tests passed")
