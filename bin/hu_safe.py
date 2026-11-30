"""
Files that survive the power going off mid-write. Until the CarPiHAT is in (and after, if its constant
12 V ever drops), key-off can cut the power at any moment; a file being rewritten right then can come
back empty, half-written or full of zero bytes.

    write_atomic(path, text_or_bytes)   the new contents, or the old ones - never a mix: written to a
                                        temp file beside it, flushed to the SD card, renamed over it, and
                                        the folder flushed too (so the rename itself is on the card). The
                                        file keeps its owner and permissions (root rewriting a user's file).
    sync_soon(path)                     an append-only log line: flushed to the card within SYNC_S seconds
                                        by a background thread (never holds up the caller).
    read_lines(path)                    a log's lines without the zero bytes a power cut can leave (a torn
                                        last line is still returned: parse each line on its own).
"""
import os, threading, time
from pathlib import Path

SYNC_S = 2.0

def _fsync_dir(d):
    try:
        fd = os.open(d, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try: os.fsync(fd)
    except OSError: pass
    finally: os.close(fd)

def write_atomic(path, data, mode=None):
    path = Path(path)
    if path.is_symlink(): path = path.resolve()
    try: st = path.stat()
    except OSError: st = None
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    raw = data.encode() if isinstance(data, str) else bytes(data)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw); f.flush(); os.fsync(f.fileno())
        if mode is not None: os.chmod(tmp, mode)
        elif st: os.chmod(tmp, st.st_mode & 0o7777)
        else: os.chmod(tmp, 0o666 & ~_umask())
        if st and os.geteuid() == 0 and (st.st_uid, st.st_gid) != (0, 0):
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        try: os.unlink(tmp)
        except OSError: pass
        raise
    _fsync_dir(path.parent)

def _umask():
    m = os.umask(0); os.umask(m); return m

# ---------------------------------------------------------------- append-only logs
_dirty, _lock, _thread = set(), threading.Lock(), None

def _sync_loop():
    while True:
        time.sleep(SYNC_S)
        flush()

def flush():
    """Flush every log written since the last flush (also called at shutdown)."""
    with _lock:
        paths = list(_dirty); _dirty.clear()
    for p in paths:
        try:
            fd = os.open(p, os.O_RDONLY)
        except OSError:
            continue
        try: os.fdatasync(fd)
        except OSError: pass
        finally: os.close(fd)

def sync_soon(path):
    global _thread
    with _lock:
        _dirty.add(str(path))
        if _thread is None:
            _thread = threading.Thread(target=_sync_loop, name="hu-safe-sync", daemon=True); _thread.start()

def read_lines(path):
    try:
        raw = Path(path).read_bytes()
    except OSError:
        return []
    return [l.decode("utf-8", "replace") for l in raw.replace(b"\0", b"").split(b"\n") if l.strip()]
