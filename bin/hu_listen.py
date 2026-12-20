"""
Voice commands (the mic button on the map): tap, say what you want, the map does it.

  "There's traffic ahead, avoid all major roads"   -> a new route around the next stretch, off the big roads
  "Avoid tolls" / "avoid highways" / "stop avoiding highways" / "find another way"
  "Switch to scenic" / "less stops" / "fastest route" / "reroute" / "cancel the route" / "undo"
  "How long until I get there?" / "How far is it?" / "What's my next turn?" / "What road is this?"
  "Track mode" / "Autocross" / "Rallycross" / "Stage rally" / "Road rally" (TSD) / "End track mode" / "Finish" (an
  autocross run's finish, while crossing it) / "Checkpoint" (TSD: marks one)

Listening: only while the button is lit (no wake word, nothing in the background), from the microphone
Settings > Sound picked (the same one CarPlay / Android Auto use), for at most LISTEN_MAX_S seconds; it
stops by itself when you stop talking. Music and CarPlay audio dip while it listens. The sound is never
kept or sent anywhere: it goes from PipeWire (pw-cat) straight into the recognizer, on the Pi.

Recognizing (ENGINES): Vosk (alphacephei.com/vosk), offline, with its small English model (~40 MB,
downloaded once on Wi-Fi into /var/lib/headunit/listen/models, kept across updates).
  commands  (the default) - Vosk listens only for the command phrases below (PHRASES): under a second on
            the Pi 4, and very accurate, because it can't mistake a word for one it doesn't know.
  free      - Vosk's whole vocabulary: any wording. Less accurate with the small model; here so free
            speech can be tried, and so a bigger engine (whisper.cpp) can be added later as another
            Engine without changing the rest: parse() already reads free text.
What was said becomes a command with parse(); the map (apps/nav/nav.js, voice commands) carries it out.
"""
import json, logging, os, re, shutil, subprocess, threading, time, zipfile
from pathlib import Path

log = logging.getLogger("hu-listen")
MODEL = "vosk-model-small-en-us-0.15"
MODEL_URL = "https://alphacephei.com/vosk/models/{name}.zip"
RATE = 16000
CHUNK = RATE // 10 * 2                 # 0.1 s of 16-bit mono
ROADS = ("major", "highways", "tolls", "unpaved", "ferries")
STYLES = ("fastest", "manual", "scenic")

# ------------------------------------------------------------------ what was said -> a command
_NORM = [  # (spoken variants -> one word), applied in order on the lower-cased text
    (r"[^a-z0-9' ]", " "), (r"\bwhat's\b", "what is"), (r"\bwhere's\b", "where is"), (r"\bit's\b", "it is"),
    (r"\bthere's\b", "there is"), (r"\bdon't\b|\bdo not\b", "dont"), (r"\bi'm\b", "i am"), (r"\bi'll\b", "i will"),
    (r"\b(free ?ways?|inter ?states?|expressways?|motorways?|turnpikes?|high ?ways?)\b", "highway"),
    (r"\b(main|big|busy|large|major|primary)\s+(roads?|streets?|routes?)\b", "majorroads"),
    (r"\btolls?(\s+roads?)?\b|\btollways?\b", "tolls"),
    (r"\b(dirt|gravel|unpaved)(\s+roads?)?\b", "unpaved"),
    (r"\bferr(y|ies)\b", "ferries"),
    (r"\b(less|fewer)\s+(stops|lights|stop signs|traffic lights)\b|\bstick shift\b|\bmanual\b", "lessstops"),
    (r"\b(scenic|pretty|prettier|twisty|twistier|fun)\b(\s+(route|way|roads?))?", "scenic"),
    (r"\b(fastest|quickest|fast|quick)\b(\s+(route|way))?", "fastest"),
    (r"\b(jam|backup|backed up|wreck|accident|crash|construction|congestion|slow ?down|stopped)\b", "traffic"),
    (r"\s+", " "),
]

def normalize(text):
    s = " " + str(text or "").lower().replace("[unk]", " ") + " "
    for a, b in _NORM: s = re.sub(a, b, s)
    return s.strip()

def _has(s, *pats):
    return any(re.search(rf"\b{p}\b", s) for p in pats)

def parse(text):
    """The command in what was said, or None. {do: avoid|allow|style|reroute|cancel|undo|ask|none, ...}:
    avoid {roads: [...ROADS], ahead: bool}   allow {roads: [] = everything}   style {style}   ask {what}."""
    s = normalize(text)
    if not s: return None
    words = set(s.split())
    if _has(s, "never mind", "nevermind", "forget it", "cancel that", "nothing"): return {"do": "none"}
    # track mode (apps/nav/track.js)
    if _has(s, "(end|stop|exit|quit|leave|close) (the )?(track mode|track session|session|autocross|rallycross|rally cross|rally|stage rally|road rally|lap timer)"):
        return {"do": "track", "on": False}
    if _has(s, "(mark )?(a |the )?checkpoint", "check point"): return {"do": "track", "what": "checkpoint"}
    if s in ("finish", "finished", "finish line", "finish here", "mark the finish", "mark finish", "that is the finish", "thats the finish"):
        return {"do": "track", "what": "finish"}
    if _has(s, "rallycross", "rally cross"): return {"do": "track", "on": True, "what": "rallycross"}
    if _has(s, "stage rally", "rally stage", "stage mode", "pace notes"): return {"do": "track", "on": True, "what": "stage"}
    if _has(s, "road rally", "tsd( rally)?", "t s d( rally)?", "time speed distance", "rally mode"): return {"do": "track", "on": True, "what": "tsd"}
    if _has(s, "autocross", "auto cross"): return {"do": "track", "on": True, "what": "autocross"}
    if _has(s, "track mode", "lap timer", "track day", "start (a |the )?session", "time my laps"): return {"do": "track", "on": True, "what": "circuit"}
    if _has(s, "undo", "put it back", "go back to the (old|last|previous|other) (route|way)", "(old|previous) route"): return {"do": "undo"}
    if _has(s, "(cancel|end|stop|quit) (the )?(route|navigation|directions|navigating)", "stop navigating", "end navigation"):
        return {"do": "cancel"}
    # questions
    if _has(s, "what time", "when will i", "arrival time", "eta", "when do i (get|arrive)"): return {"do": "ask", "what": "arrive"}
    if _has(s, "next (turn|exit|step|direction)", "where do i turn", "what is next", "what do i do next", "when do i turn"):
        return {"do": "ask", "what": "next_turn"}
    if _has(s, "how long", "how much longer", "how many minutes", "how much time"): return {"do": "ask", "what": "eta"}
    if _has(s, "how far", "how many (miles|kilometers|kilometres)", "distance"): return {"do": "ask", "what": "left_dist"}
    if _has(s, "what (road|street|highway)", "which (road|street|highway)", "where am i", "road (is this|am i on)", "street (is this|am i on)"):
        return {"do": "ask", "what": "road"}
    roads = [r for r, w in (("major", "majorroads"), ("highways", "highway"), ("tolls", "tolls"), ("unpaved", "unpaved"),
                            ("ferries", "ferries")) if w in words]
    if "major" in roads and "highways" in roads: roads.remove("highways")          # (major roads include them)
    allow = _has(s, "stop avoiding", "dont avoid", "allow", "(use|take) .*again", "its ok to use", "it is ok to use", "go back to (using|all)",
                 "(use|take) (all|any) roads", "all roads (again|are fine|are ok)", "no (more )?avoid")
    if allow: return {"do": "allow", "roads": roads}
    ahead = "traffic" in words or _has(s, "(another|different|other|new) (way|route)", "go around", "get around", "way around",
                                       "road (is )?(closed|blocked)", "closed ahead", "blocked ahead")
    if roads or (ahead and not _has(s, "reroute|recalculate")):
        if roads or _has(s, "avoid", "around", "another", "different", "other", "new", "ahead", "traffic", "closed", "blocked", "get off", "stay off"):
            return {"do": "avoid", "roads": roads, "ahead": bool(ahead)}
    for st, w in (("scenic", "scenic"), ("manual", "lessstops"), ("fastest", "fastest")):
        if w in words: return {"do": "style", "style": st}
    if _has(s, "reroute", "re route", "recalculate", "route again", "new route", "find (a )?route"): return {"do": "reroute"}
    return None

# The phrases the "commands" engine listens for (Vosk joins them: "there's traffic ahead avoid all major roads").
# Every one parses; tools/tests/test_listen.py checks that.
PHRASES = [
    "there's traffic ahead", "traffic ahead", "there's a wreck ahead", "there's an accident ahead", "there's construction ahead",
    "the road is closed ahead", "go around the traffic", "avoid the traffic", "find another way", "find a different route",
    "avoid all major roads", "avoid major roads", "avoid main roads", "avoid highways", "avoid the highway", "avoid freeways",
    "avoid the interstate", "avoid interstates", "avoid tolls", "avoid toll roads", "avoid dirt roads", "avoid unpaved roads",
    "avoid ferries", "stay off the highway", "get off the highway", "no highways", "no tolls",
    "stop avoiding highways", "stop avoiding tolls", "stop avoiding major roads", "stop avoiding", "use highways again",
    "use all roads", "it's ok to use highways", "don't avoid tolls",
    "switch to scenic", "take the scenic route", "scenic route", "use less stops", "less stops", "fewer stops", "fewer lights",
    "fastest route", "take the fastest route", "switch to fastest", "switch to less stops",
    "reroute", "route again", "recalculate", "cancel the route", "end the route", "stop navigation", "undo", "go back to the old route",
    "never mind", "cancel that",
    "track mode", "start track mode", "lap timer", "autocross", "start autocross", "end track mode", "end the session", "stop track mode",
    "finish", "mark the finish",
    "rallycross", "start rallycross", "stage rally", "start stage rally", "road rally", "tsd rally", "time speed distance",
    "end rallycross", "end the rally", "checkpoint", "mark checkpoint",
    "how long until i get there", "how much longer", "how long is left", "what time will i get there", "when will i arrive",
    "what's my arrival time", "how far is it", "how far to go", "how many miles left", "what's my next turn", "where do i turn",
    "how far to the next turn", "what's next", "what road is this", "what street is this", "what road am i on", "where am i",
]

def grammar():
    """The commands engine's word list for Vosk: the phrases, and "[unk]" for anything else."""
    return json.dumps(sorted(set(PHRASES)) + ["[unk]"])

# ------------------------------------------------------------------ recognizers
class Engine:
    """One way of turning speech into text. session() -> an object with feed(pcm) -> True when the
    speaker has stopped (end of the utterance), partial() and final() -> text."""
    name = "?"
    def ready(self): return False
    def prepare(self): pass
    def session(self): raise NotImplementedError
    def unload(self): pass

class VoskEngine(Engine):
    def __init__(self, model_dir, commands=True):
        self.model_dir, self.commands = Path(model_dir), commands
        self.name = "commands" if commands else "free"
        self._model = None; self._lock = threading.Lock()
    def ready(self):
        return (self.model_dir / "am").is_dir() or (self.model_dir / "final.mdl").exists()
    def prepare(self): self.model()
    def model(self):
        with self._lock:
            if self._model is None:
                import vosk
                vosk.SetLogLevel(-1)
                t0 = time.monotonic(); self._model = vosk.Model(str(self.model_dir))
                log.info("speech model loaded in %.1f s", time.monotonic() - t0)
            return self._model
    def session(self):
        import vosk
        rec = vosk.KaldiRecognizer(self.model(), RATE, grammar()) if self.commands else vosk.KaldiRecognizer(self.model(), RATE)
        class S:
            text = ""
            def feed(s, pcm):
                if rec.AcceptWaveform(pcm):
                    s.text = (s.text + " " + json.loads(rec.Result()).get("text", "")).strip()
                    return bool(s.text.replace("[unk]", "").strip())
                return False
            def partial(s): return (s.text + " " + json.loads(rec.PartialResult()).get("partial", "")).strip()
            def final(s): return (s.text + " " + json.loads(rec.FinalResult()).get("text", "")).strip()
        return S()
    def unload(self):
        with self._lock: self._model = None

ENGINES = {"commands": lambda d: VoskEngine(d, True), "free": lambda d: VoskEngine(d, False)}

# ------------------------------------------------------------------ the model download
def model_dir(data):
    return Path(data) / "models" / MODEL

def download(data, fetch=None, url=None):
    """The speech model, once (on Wi-Fi). True when it's there. fetch(url) -> bytes (tests)."""
    dest = model_dir(data)
    if (dest / "am").is_dir(): return True
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / ".download"; shutil.rmtree(tmp, ignore_errors=True); tmp.mkdir()
    z = tmp / "model.zip"
    try:
        if fetch: z.write_bytes(fetch(url or MODEL_URL.format(name=MODEL)))
        else:
            import urllib.request
            with urllib.request.urlopen(url or MODEL_URL.format(name=MODEL), timeout=60) as r, open(z, "wb") as f:
                shutil.copyfileobj(r, f, 1 << 20)
        with zipfile.ZipFile(z) as zf:
            for m in zf.namelist():                     # (nothing outside the folder)
                if m.startswith("/") or ".." in Path(m).parts: raise ValueError(f"bad path in the model zip: {m}")
            zf.extractall(tmp / "x")
        got = tmp / "x" / MODEL
        if not (got / "am").is_dir(): raise ValueError("the model zip isn't the expected model")
        os.replace(got, dest)
        return True
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

# ------------------------------------------------------------------ listening
class Listener:
    """One command at a time: record from the microphone until the speaker stops, recognize, parse."""
    def __init__(self, data, engine="commands", record_cmd=None, max_s=8.0, quiet_s=5.0, idle_unload=600):
        self.data = Path(data)
        self.engine_name = engine if engine in ENGINES else "commands"
        self.engine = ENGINES[self.engine_name](model_dir(self.data))
        self.record_cmd = record_cmd or ["pw-cat", "--record", "--rate", str(RATE), "--channels", "1", "--format", "s16", "-"]
        self.max_s, self.quiet_s, self.idle_unload = max_s, quiet_s, idle_unload
        self.busy = False; self._stop = threading.Event(); self.last = 0.0; self.downloading = False

    def state(self):
        return "ready" if self.engine.ready() else "downloading" if self.downloading else "missing"

    def stop(self): self._stop.set()

    def idle(self):
        if self.last and not self.busy and time.monotonic() - self.last > self.idle_unload: self.engine.unload(); self.last = 0.0

    def listen(self, target=None, on_start=None):
        """{"text", "cmd", "ms"} or {"error": busy|no_model|downloading|nothing|mic}. Blocks (run it in a thread)."""
        if self.busy: return {"error": "busy"}
        if not self.engine.ready(): return {"error": "downloading" if self.downloading else "no_model"}
        self.busy = True; self._stop.clear(); t0 = time.monotonic()
        cmd = list(self.record_cmd)
        if target and "--target" not in cmd: cmd[1:1] = ["--target", target]
        proc = None
        try:
            sess = self.engine.session()                      # (the model loads here the first time: ~1-2 s on the Pi)
            if on_start: on_start()
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            heard_at, text, ended = None, "", False
            while not self._stop.is_set():
                pcm = proc.stdout.read(CHUNK)
                if not pcm: break
                el = time.monotonic() - t0
                if sess.feed(pcm): ended = True; break
                if heard_at is None and sess.partial().replace("[unk]", "").strip(): heard_at = el
                if el > self.max_s or (heard_at is None and el > self.quiet_s): break
            text = sess.final().replace("[unk]", " ")
            text = re.sub(r"\s+", " ", text).strip()
            if not text: return {"error": "nothing", "ms": int((time.monotonic() - t0) * 1000)}
            return {"text": text, "cmd": parse(text), "ended": ended, "ms": int((time.monotonic() - t0) * 1000), "engine": self.engine_name}
        except FileNotFoundError:
            return {"error": "mic"}
        except Exception as e:                               # (a broken model, Vosk missing): said, not a crash
            log.warning("listening: %s", e); return {"error": "engine"}
        finally:
            if proc:
                try: proc.terminate(); proc.wait(2)
                except Exception: pass
            self.busy = False; self.last = time.monotonic()

def tone(freq=880.0, ms=110, rate=48000, gain=0.25, rise=False):
    """A short beep as WAV bytes: the "listening" cue (and a lower one when it's done)."""
    import io, math, struct, wave
    n = int(rate * ms / 1000); out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate)
        frames = bytearray()
        for i in range(n):
            f = freq * (1 + 0.25 * i / n) if rise else freq
            env = min(1.0, i / (rate * 0.008), (n - i) / (rate * 0.02))
            frames += struct.pack("<h", int(32767 * gain * env * math.sin(2 * math.pi * f * i / rate)))
        w.writeframes(bytes(frames))
    return out.getvalue()
