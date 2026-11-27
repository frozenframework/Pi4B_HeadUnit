#!/usr/bin/env python3
"""Stand-in for busctl / bluetoothctl / pw-dump / wpctl in tests (tools/tests/test_bt_speaker.py): one
program, called by those names (symlinks), sharing a state file ($FAKE_BT_STATE). Every call is logged.
Like BlueZ: a device's signal (RSSI) shows only while a scan runs (`bluetoothctl --timeout N scan on`
lasts N seconds), "hidden" devices show up once scanned, and "temp" ones (unpaired) are dropped again
when the scan ends."""
import fcntl, json, os, signal, sys, time
from pathlib import Path

ST = Path(os.environ["FAKE_BT_STATE"])
_lock = open(str(ST) + ".lock", "w"); fcntl.flock(_lock, fcntl.LOCK_EX)      # (the bridge calls these from several threads)
st = json.loads(ST.read_text())
me = Path(sys.argv[0]).name; args = sys.argv[1:]
st.setdefault("calls", []).append([me] + args)
A2DP = "0000110b-0000-1000-8000-00805f9b34fb"
def save():
    tmp = ST.with_suffix(".tmp"); tmp.write_text(json.dumps(st)); os.replace(tmp, ST)
def path(mac): return "/org/bluez/hci0/dev_" + mac.replace(":", "_")
def by_path(p): return next(d for d in st["devices"] if path(d["address"]) == p)
def visible(d):
    if d.get("paired") or st.get("scanning"): return True
    if d.get("hidden"):                       # temp: kept a moment after the scan (BlueZ: TemporaryTimeout, 30 s)
        return bool(st.get("scanned")) and (not d.get("temp") or time.time() - st.get("scan_end", 0) < float(os.environ.get("FAKE_BT_TEMP_S", "0.6")))
    return True

if me == "busctl":
    a = [x for x in args if not x.startswith("--")]
    if a[:2] == ["call", "org.bluez"] and a[3:5] == ["org.freedesktop.DBus.ObjectManager", "GetManagedObjects"] and \
       "--json=short" in args and any(d.get("mfr") and visible(d) for d in st["devices"]):
        save(); print("Failed to create new json object: Invalid argument", file=sys.stderr); sys.exit(1)   # (busctl and a{qv})
    if a[:2] == ["call", "org.bluez"] and a[3:5] == ["org.freedesktop.DBus.ObjectManager", "GetManagedObjects"]:
        objs = {"/org/bluez/hci0": {"org.bluez.Adapter1": {"Powered": {"type": "b", "data": True}}}}
        for d in st["devices"]:
            if not visible(d): continue
            dev = {"Address": {"data": d["address"]}, "Alias": {"data": d["name"]}, "Paired": {"data": d.get("paired", False)},
                   "Connected": {"data": d.get("connected", False)}, "Trusted": {"data": d.get("trusted", False)},
                   "UUIDs": {"data": d.get("uuids", [])}, "Icon": {"data": d.get("icon", "")}}
            if d.get("appearance"): dev["Appearance"] = {"data": d["appearance"]}
            if st.get("scanning") and d.get("rssi") is not None: dev["RSSI"] = {"data": d["rssi"]}
            objs[path(d["address"])] = {"org.bluez.Device1": dev}
        print(json.dumps({"type": "a{oa{sa{sv}}}", "data": [objs]}))
    elif a[:1] == ["call"] and a[3] == "org.bluez.Device1":
        d = by_path(a[2]); m = a[4]
        if d.get("fail") == m: save(); print(f"Call failed: {d.get('error', 'Page Timeout')}", file=sys.stderr); sys.exit(1)
        if m == "Pair": d["paired"] = True
        elif m in ("ConnectProfile", "Connect"):
            d["connected"] = True
            st.setdefault("sinks", []).append({"id": 90 + len(st["sinks"]), "name": "bluez_output." + d["address"].replace(":", "_") + ".1", "bt": d["address"]})
        elif m == "Disconnect":
            d["connected"] = False; st["sinks"] = [s for s in st["sinks"] if s.get("bt") != d["address"]]
    elif a[:1] == ["call"] and a[3] == "org.bluez.Adapter1" and a[4] == "RemoveDevice":
        st["devices"] = [d for d in st["devices"] if path(d["address"]) != a[6]]
    elif a[:1] == ["set-property"]:
        by_path(a[2])["trusted"] = a[-1] == "true"
elif me == "bluetoothctl":
    if "scan" in args:
        secs = float(args[args.index("--timeout") + 1]) if "--timeout" in args else 1
        st["scanning"] = True; save(); _lock.close()
        def over(*_):
            lk = open(str(ST) + ".lock", "w"); fcntl.flock(lk, fcntl.LOCK_EX)
            s2 = json.loads(ST.read_text()); s2["scanning"] = False; s2["scanned"] = True; s2["scan_end"] = time.time()
            tmp = ST.with_suffix(".tmp"); tmp.write_text(json.dumps(s2)); os.replace(tmp, ST); sys.exit(0)
        signal.signal(signal.SIGTERM, over)
        time.sleep(min(secs, float(os.environ.get("FAKE_BT_SCAN_MAX", "1.5")))); over()
    elif args[:1] == ["show"]: print("Controller B8:27:EB:00:00:01 (public)\n\tName: miata-headunit\n\tPowered: yes")
    elif args[:1] == ["devices"]:
        for d in st["devices"]:
            if visible(d): print(f"Device {d['address']} {d['name']}")
    elif args[:1] == ["info"]:
        d = next((x for x in st["devices"] if x["address"] == args[1] and visible(x)), None)
        if d:
            yn = lambda k: "yes" if d.get(k) else "no"
            print(f"Device {d['address']} (public)\n\tName: {d['name']}\n\tAlias: {d['name']}\n\tIcon: {d.get('icon', '')}\n"
                  f"\tPaired: {yn('paired')}\n\tTrusted: {yn('trusted')}\n\tConnected: {yn('connected')}")
            if d.get("appearance"): print(f"\tAppearance: 0x{d['appearance']:04x}")
            for u in d.get("uuids", []): print(f"\tUUID: Audio Sink                ({u})")
            if st.get("scanning") and d.get("rssi") is not None: print(f"\tRSSI: 0x{d['rssi'] & 0xffffffff:08x} ({d['rssi']})")   # (as bluetoothctl 5.8x prints it)
elif me == "pw-dump":
    out = []
    for s in st.get("sinks", []):
        props = {"media.class": "Audio/Sink", "node.name": s["name"], "priority.session": s.get("priority", 1000)}
        if s.get("bt"): props["api.bluez5.address"] = s["bt"]
        out.append({"id": s["id"], "type": "PipeWire:Interface:Node", "info": {"props": props}})
    for s in st.get("sources", []):
        out.append({"id": s["id"], "type": "PipeWire:Interface:Node", "info": {"props": {"media.class": "Audio/Source", "node.name": s["name"], "node.description": s.get("desc", s["name"])}}})
    print(json.dumps(out))
elif me == "wpctl":
    if args[:1] == ["set-default"]: st["default"] = int(args[1])
    elif args[:1] == ["inspect"]:
        s = next((x for x in st.get("sinks", []) if x["id"] == st.get("default")), None)
        print(f'id {st.get("default")}, type PipeWire:Interface:Node\n  node.name = "{s["name"] if s else ""}"')
save()
