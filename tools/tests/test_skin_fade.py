"""Skin changes glide (1.2.94): the map's colours slide to the new skin's without reloading the map (it used to be
thrown away and drawn again - a blink); fonts, icons and per-feature colours fade out, change halfway and fade back
in; the menus, the arrow and the night shade glide with it; an app open over the map follows at once. In the real nav
page in a browser, at the Miata's size. Needs node + playwright (chromium) for parts 2-6; skipped otherwise."""
import json, os, shutil, socket, subprocess, sys, tempfile, time, urllib.request
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
strip = lambda s: "\n".join(l.split("//")[0] if "://" not in l else l for l in s.splitlines())
nav = strip((ROOT / "apps/nav/nav.js").read_text())
hu = (ROOT / "apps/common/hu.js").read_text()
css = (ROOT / "apps/nav/nav.css").read_text(); hucss = (ROOT / "apps/common/hu.css").read_text()
themes = {t["id"]: t for t in json.loads((ROOT / "apps/styles/themes.json").read_text())}
style = lambda i: json.loads((ROOT / f"apps/styles/{i}.json").read_text())

# 1) wiring
st = nav.split("async function setTheme")[1].split("\n}\n")[0]
assert "morphTo(t)" in st and "reloadStyle(t)" in st and "setStyle" not in st, "a skin change glides; reloads only as the fallback"
assert nav.count("state.map.setStyle(") == 1 and "setStyle(" in nav.split("function reloadStyle")[1].split("\n}\n")[0]
assert "applyUiTheme(t.id, THEME_FADE)" in st and "postMessage({ huTheme: t.id }, location.origin)" in st
assert "export const THEME_FADE = 2000;" in hu and "applyUiTheme(s.theme, THEME_FADE)" in hu and "e.data?.huTheme" in hu and "e.origin === location.origin" in hu
assert "CSS.registerProperty({ name: `--${k}`, syntax: '<color>'" in hu, "the colours as typed colours, so they blend"
assert all(f"--{k} var(--fade) ease-in-out" in hucss for k in ("bg", "panel", "text", "muted", "accent", "accent2", "warn")) and "--fade: 2s;" in hucss
assert "transition: opacity 2s ease-in-out, visibility 0s linear 2s;" in css and "#nightveil.on { opacity: .35;" in css and "classList.toggle('on', shade)" in nav
assert ".hu-vehicle path, .hu-dest circle { transition: fill 2s ease-in-out, stroke 2s ease-in-out; }" in css
assert 'id="nightveil" class="hidden"' not in (ROOT / "apps/nav/index.html").read_text()
assert "const FADE_HALF = THEME_FADE / 2, FADE_WAIT = 2500;" in nav
for f in ("addRouteLayers", "addChoiceLayers", "addFuelLayer"):
    body = nav.split(f"function {f}()")[1].split("\n}\n")[0]
    assert "ownPaint(" in body and "t.route.color" not in body and "t.route.casing" not in body, f"{f}: colours from ownPaint (the same as a skin change)"
# every pair of skins can glide: the same sources and glyphs, their layers in the same order
ids = list(themes)
for a in ids:
    for b in ids:
        A, B = style(a), style(b)
        assert A["sources"] == B["sources"] and A["glyphs"] == B["glyphs"], (a, b)
        ka = [l["id"] for l in A["layers"] if l["id"] in {x["id"] for x in B["layers"]}]
        kb = [l["id"] for l in B["layers"] if l["id"] in {x["id"] for x in A["layers"]}]
        assert ka == kb, ("layers in another order: that pair would reload", a, b)
print(f"1) a skin change glides (reload only as the fallback); all {len(ids)} skins pair up; menus, arrow, shade glide with the map")

if not shutil.which("node") or subprocess.run(["node", "-e", "require('playwright')"], capture_output=True).returncode != 0:
    print("2) skipped (needs node + playwright)"); print("skin fade: all tests passed"); sys.exit(0)

T = Path(tempfile.mkdtemp())
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
for d in ("user", "log", "run", "bin"): (T / d).mkdir()
(T / "user" / "settings.json").write_text(json.dumps({"units": "imperial", "theme": "neon-overdrive", "dayNight": False}))
(T / "hu.conf").write_text(f"BRIDGE_PORT={port}\nGPSD_PORT=1\nPHONE_LINK=0\nCONTACTS=0\nROUTING_WARM_DELAY=9999\nDIAG_AUTO=0\nAUDIO_ROUTE=0\nLISTEN=0\nDIAG_UPLOAD_START_WAIT=9999\n")
env = {**os.environ, "HU_CONF": str(T / "hu.conf"), "USER_DIR": str(T / "user"), "DATA_DIR": str(T / "data"), "APP_DIR": str(ROOT / "apps"),
       "USAGE_LOG_DIR": str(T / "log"), "MEDIA_ROOT": str(T / "m"), "POWER_STATE_FILE": str(T / "st.json"), "HOME": str(T), "XDG_RUNTIME_DIR": str(T / "run")}
br = subprocess.Popen([sys.executable, str(ROOT / "bin/hu-bridge.py")], env=env, stdout=open(T / "b.log", "w"), stderr=subprocess.STDOUT)
js = r"""
const { chromium } = require('playwright');
(async () => {
  const [port] = process.argv.slice(2);
  const b = await chromium.launch(); const p = await b.newPage({ viewport: { width: 1280, height: 400 } });
  const errors = []; p.on('pageerror', e => errors.push(String(e)));
  // the styles name the head unit's own port for icons and fonts: here, this test's bridge
  await p.route('http://127.0.0.1:8765/**', async r => { const res = await r.fetch({ url: r.request().url().replace(':8765/', `:${port}/`) });
    await r.fulfill({ response: res, headers: { ...res.headers(), 'access-control-allow-origin': '*' } }); });
  // another kind of map for one skin (other glyphs): that one has to reload
  await p.route('**/apps/styles/after-midnight.json', async r => { const res = await r.fetch(); const j = await res.json(); j.glyphs = j.glyphs.replace('/fonts/', '/fonts//'); await r.fulfill({ json: j }); });
  await p.goto(`http://127.0.0.1:${port}/apps/nav/index.html`); await p.addStyleTag({ content: '#nomaps{display:none!important}' });
  await p.waitForFunction(() => window.huMap && window.huMap.loaded() && window.huMap.getLayer('hu-route-line') && window.huMap.getLayer('hu-fuel'), null, { timeout: 30000 });
  await p.waitForTimeout(1000);
  await p.evaluate(() => { window.__reloads = 0; huMap.on('style.load', () => window.__reloads++); });
  const pick = (id) => p.evaluate(async (id) => {
    document.getElementById('themeBtn').click();
    for (let i = 0; i < 50 && !document.querySelector('#themeCards .tcard'); i++) await new Promise(r => setTimeout(r, 20));
    [...document.querySelectorAll('#themeCards .tcard')].find(c => c.querySelector('img').src.includes(`/${id}.png`)).click();
  }, id);
  const snap = () => p.evaluate(() => {
    const s = huMap.getStyle(), clean = (o) => Object.fromEntries(Object.entries(o || {}).filter(([k]) => !k.endsWith('-transition')));
    const css = getComputedStyle(document.documentElement), veh = document.querySelector('.hu-vehicle .vbody');
    const col = (c) => [c.r, c.g, c.b].map(x => Math.round(x * 255));
    return { layers: s.layers.map(l => ({ id: l.id, paint: clean(l.paint), layout: l.layout || {}, filter: l.filter ?? null, minzoom: l.minzoom ?? 0, maxzoom: l.maxzoom ?? 24 })),
      bgNow: col(huMap.getLayer('background').paint.get('background-color')), poisOpacity: huMap.getLayer('pois').paint.get('text-opacity').constantOr?.(1) ?? huMap.getLayer('pois').paint.get('text-opacity'),
      poisOpacitySet: huMap.getPaintProperty('pois', 'text-opacity') ?? null, poisFont: huMap.getLayoutProperty('pois', 'text-font'),
      uiBg: css.getPropertyValue('--bg').trim(), uiFont: css.getPropertyValue('--font').trim(), fading: document.documentElement.classList.contains('hu-fade'),
      vehicle: getComputedStyle(veh).fill, vehicleSet: veh.style.fill, reloads: window.__reloads, theme: document.documentElement.dataset.theme };
  });
  const icon = (sheet) => p.evaluate(async (sheet) => {      // the map's 'arrow' icon vs the skin's own sheet
    const have = huMap.style.getImage('arrow').data; const idx = await (await fetch(`/apps/sprites/${sheet}/sprite.json`)).json();
    const bmp = await createImageBitmap(await (await fetch(`/apps/sprites/${sheet}/sprite.png`)).blob());
    const c = document.createElement('canvas'); c.width = bmp.width; c.height = bmp.height; const g = c.getContext('2d'); g.drawImage(bmp, 0, 0);
    const r = idx.arrow, want = g.getImageData(r.x, r.y, r.width, r.height).data;
    let diff = 0; for (let i = 0; i < want.length; i++) diff = Math.max(diff, Math.abs(want[i] - have.data[i]));
    return diff;
  }, sheet);
  const out = { start: await snap(), iconStart: await icon('neon-overdrive') };
  await pick('sunset-junction');
  await p.waitForTimeout(550); out.mid = await snap();
  await p.waitForTimeout(3400); out.day = await snap(); out.iconDay = await icon('sunset-junction');
  out.own = await p.evaluate(() => Object.fromEntries(['hu-route-glow', 'hu-route-casing', 'hu-route-line', 'hu-opts-casing', 'hu-opts-line', 'hu-fuel']
    .map(id => [id, huMap.getLayer(id).type === 'line' ? { line: huMap.getPaintProperty(id, 'line-color') ?? null }
      : { text: huMap.getPaintProperty(id, 'text-color') ?? null, halo: huMap.getPaintProperty(id, 'text-halo-color') ?? null,
          icon: huMap.getPaintProperty(id, 'icon-opacity') ?? null, font: huMap.getLayoutProperty(id, 'text-font') }])));
  await pick('neon-overdrive'); await p.waitForTimeout(4000); out.night = await snap(); out.iconNight = await icon('neon-overdrive');
  // a change of mind halfway: ends on the last one picked
  await pick('sunset-junction'); await p.waitForTimeout(300); await pick('street-heat'); await p.waitForTimeout(4500); out.mind = await snap();
  // an app open over the map follows at once (not at its next look, up to 20 s later)
  await p.evaluate(() => document.querySelector('[data-app-btn="music"]').click());
  await p.waitForFunction(() => { const f = document.querySelector('#appLayer iframe[data-app="music"]'); return f && f.contentDocument?.documentElement.dataset.theme; }, null, { timeout: 15000 });
  await pick('neon-overdrive'); await p.waitForTimeout(1200);
  out.app = await p.evaluate(() => { const d = document.querySelector('#appLayer iframe[data-app="music"]').contentDocument.documentElement; return { theme: d.dataset.theme, fading: d.classList.contains('hu-fade') }; });
  await p.evaluate(() => document.querySelector('[data-app-btn="map"]').click());
  // another kind of map: reloaded, as before
  await pick('after-midnight'); await p.waitForTimeout(3000); out.other = await snap();
  await p.waitForTimeout(5500);                               // (the usage log goes out every 5 s)
  out.errors = errors; console.log(JSON.stringify(out)); await b.close();
})();"""
try:
    for _ in range(80):
        try: urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2); break
        except OSError: time.sleep(0.25)
    (T / "t.js").write_text(js)
    r = subprocess.run(["node", str(T / "t.js"), str(port)], capture_output=True, text=True, timeout=180, cwd=str(T))
    assert r.returncode == 0, r.stdout[-1500:] + r.stderr[-1500:]
    o = json.loads(r.stdout.strip().splitlines()[-1])
    usage = "".join(f.read_text() for f in (T / "log").glob("*.jsonl"))
finally:
    br.terminate()

assert not o["errors"], o["errors"]
rgb = lambda h: f"rgb({int(h[1:3], 16)}, {int(h[3:5], 16)}, {int(h[5:7], 16)})"
def same_as_style(sn, sid):
    want = style(sid)["layers"]
    base = [l for l in sn["layers"] if not l["id"].startswith("hu-")]
    assert [l["id"] for l in base] == [l["id"] for l in want], ("layers", sid)
    for h, w in zip(base, want):
        for k in ("paint", "layout"):
            assert h[k] == (w.get(k) or {}), (sid, h["id"], k, {x: (h[k].get(x), (w.get(k) or {}).get(x)) for x in set(h[k]) | set(w.get(k) or {}) if h[k].get(x) != (w.get(k) or {}).get(x)})
        assert h["filter"] == w.get("filter") and h["minzoom"] == w.get("minzoom", 0) and h["maxzoom"] == w.get("maxzoom", 24), (sid, h["id"])

# 2) neon -> sunset: no reload; halfway through the colours are in between; labels fade out; the menus glide
s0, m, d = o["start"], o["mid"], o["day"]
assert d["reloads"] == 0, "the map wasn't reloaded"
same_as_style(d, "sunset-junction")
nb, db = s0["bgNow"], d["bgNow"]
assert all(min(x, y) - 1 <= z <= max(x, y) + 1 for x, y, z in zip(nb, db, m["bgNow"])) and m["bgNow"] not in (nb, db), ("in between", nb, m["bgNow"], db)
assert m["poisOpacitySet"] == 0 and 0 < m["poisOpacity"] < 0.9 and m["poisFont"] == s0["poisFont"], ("labels fading out, old font until halfway", m)
assert d["poisOpacitySet"] is None and d["poisFont"] != s0["poisFont"], "back in, in the new font"
assert m["fading"] and m["uiBg"] not in (rgb(themes["neon-overdrive"]["ui"]["bg"]), rgb(themes["sunset-junction"]["ui"]["bg"])), ("menus in between", m["uiBg"])
assert m["uiFont"] == s0["uiFont"] and d["uiFont"] == f'"{themes["sunset-junction"]["font"]}"' and not d["fading"], "the menu font changes halfway"
assert d["uiBg"] == rgb(themes["sunset-junction"]["ui"]["bg"])
assert m["vehicleSet"] == rgb(themes["sunset-junction"]["vehicle"]["fill"]) and m["vehicle"] != m["vehicleSet"] and d["vehicle"] == d["vehicleSet"], "the arrow glides"
assert o["iconStart"] <= 2 and o["iconDay"] <= 2, ("the icons swapped to the new skin's", o["iconStart"], o["iconDay"])
sj = themes["sunset-junction"]; f = {**{"fg": sj["ui"]["accent"]}, **sj.get("fuel", {})}
assert o["own"]["hu-route-line"]["line"] == sj["route"]["color"] and o["own"]["hu-route-casing"]["line"] == sj["route"]["casing"] and o["own"]["hu-route-glow"]["line"] == sj["route"]["glow"]
assert o["own"]["hu-opts-line"]["line"] == sj["route"]["color"] and o["own"]["hu-opts-casing"]["line"] == sj["route"]["casing"]
assert o["own"]["hu-fuel"]["text"] == f["fg"] and o["own"]["hu-fuel"]["halo"] == sj["ui"]["bg"] and o["own"]["hu-fuel"]["icon"] is None
assert o["own"]["hu-fuel"]["font"] == d["poisFont"], "gas station names follow the place-label font"
print(f"2) neon -> sunset: no reload; halfway the map's colours are in between ({nb} -> {m['bgNow']} -> {db}), labels fading out in the old font, "
      "the menus and the arrow in between; then everything exactly the new skin's - fonts, icons, our layers")

# 3) and back: the glow layer only the night skins have comes back in its place
n = o["night"]; assert n["reloads"] == 0; same_as_style(n, "neon-overdrive"); assert o["iconNight"] <= 2
assert any(l["id"] == "hu_glow_major" for l in n["layers"]) and not any(l["id"] == "hu_glow_major" for l in d["layers"])
print("3) sunset -> neon: no reload; the night-only glow layer added in its place; exactly the neon style again")

# 4) a change of mind halfway: the last one wins, still no reload
assert o["mind"]["reloads"] == 0 and o["mind"]["theme"] == "street-heat"; same_as_style(o["mind"], "street-heat")
print("4) changed again halfway (sunset, then street heat): ends exactly on street heat, no reload")

# 5) an app open over the map glides along at once
assert o["app"] == {"theme": "neon-overdrive", "fading": True}, o["app"]
print("5) the music app open over the map: changed with the map (within 1.2 s), gliding")

# 6) another kind of map: reloaded as before (the fallback); the usage log tells which happened
assert o["other"]["reloads"] == 1 and o["other"]["theme"] == "after-midnight"
ev = [json.loads(l) for l in usage.splitlines() if l.strip()]
fades = [e for e in ev if e.get("event") == "skin_fade"]; reloads = [e for e in ev if e.get("event") == "skin_reload"]
assert len(fades) >= 3 and all(e["ms"] < 4000 and "wait" in e for e in fades) and [e["theme"] for e in reloads] == ["after-midnight"], (fades, reloads)
print(f"6) a different kind of map reloads as before; usage log: skin_fade x{len(fades)} (in {max(e['ms'] for e in fades)} ms at most), skin_reload x1")
print("skin fade: all tests passed")
