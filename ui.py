#!/usr/bin/env python3
"""Waterline: the local web page for the AI Evade Bench.  Start it with `./run.sh ui`.

Serves web/ at http://127.0.0.1:8800 and runs bench.py for every button, exactly as ./run.sh
would, so the page, the terminal and /bench in the chat always behave the same.

Started on demand (mac/install.sh): macOS holds port 8800 and starts this file with --launchd the
moment the page (bookmark or the Waterline app) opens; it quits by itself once no page has been
open and no run going for --quit-when-idle seconds (10 minutes), and macOS starts it again next time.

Who can reach it: only this Mac. The server listens on 127.0.0.1, refuses requests whose Host
isn't 127.0.0.1/localhost (so another website can't reach it through DNS tricks), and every POST
must carry the random token this server wrote into the page when it served it (so another
website open in the same browser can't press the buttons).

Privacy: sample text comes in (pasted or dropped) and bench.add_bytes writes it to corpus/.
What this server sends back is scores, counts and status: bench.py's output, and the round
history read from the run logs field by field, numbers only. The one exception is a final text
the person asks to read: "Open final text" either hands the saved file to TextEdit (xdg-open on
Linux) or, with "On this page", sends that one text to the page (/api/final, token required).
The Sapling key stays in .env and is only ever sent to Sapling.

The rewriter list (/api/rewriters) asks each local model server (Ollama, LM Studio, and any in
rewriters.json) which models it has. That request carries no sample text. A server added from
the page must be on this computer. A cloud service (OpenAI, Google Gemini, OpenRouter) is asked
for its model list only when the person opens it in the picker (/api/models, token required):
that request carries the bench's key for that service, to that service's own address, and no
sample text. Keys are never sent to the page; they're typed in Terminal (./setup.sh --key NAME).
"""
import argparse
import base64
import fcntl
import hashlib
import json
import os
import re
import secrets
import shlex
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


def launchd_socket(name="Listener"):
    """The listening socket launchd holds for this job (mac/install.sh's login item)."""
    import ctypes
    libc = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
    fn = libc.launch_activate_socket
    fn.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.POINTER(ctypes.c_int)),
                   ctypes.POINTER(ctypes.c_size_t)]
    fn.restype = ctypes.c_int
    fds, cnt = ctypes.POINTER(ctypes.c_int)(), ctypes.c_size_t(0)
    err = fn(name.encode(), ctypes.byref(fds), ctypes.byref(cnt))
    if err:
        raise OSError(err, os.strerror(err))
    try:
        found = [fds[i] for i in range(cnt.value)]
    finally:
        libc.free.argtypes = [ctypes.c_void_p]
        libc.free(fds)
    if not found:
        raise OSError("launchd handed over no socket")
    for extra in found[1:]:
        os.close(extra)
    sock = socket.socket(fileno=found[0])
    sock.setblocking(False)
    return sock


def fail_waiting(sock, reason):
    """Answer the connections waiting on launchd's socket with a short error and let them go.
    Without this, a start that fails leaves the browser spinning while launchd starts this file
    again every 10 seconds for the connection nobody accepted."""
    body = (f"Waterline couldn't start: {reason}\n\nOpen Terminal in the bench folder and run "
            f"./run.sh ui to see why.\n").encode("utf-8", "replace")
    head = (f"HTTP/1.0 503 Service Unavailable\r\nContent-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n").encode()
    sock.setblocking(False)
    quiet_since = time.monotonic()
    while time.monotonic() - quiet_since < 1.0:      # until nothing new has arrived for a second
        try:
            conn, _ = sock.accept()
        except (BlockingIOError, InterruptedError):
            time.sleep(0.05)
            continue
        except OSError:
            break
        quiet_since = time.monotonic()
        try:
            conn.setblocking(True)
            conn.settimeout(2)
            try:
                conn.recv(65536)
            except OSError:
                pass
            conn.sendall(head + body)
        except OSError:
            pass
        finally:
            conn.close()


LAUNCHD_SOCK = None
if "--launchd" in sys.argv[1:]:
    try:
        LAUNCHD_SOCK = launchd_socket()
    except OSError as e:
        sys.exit(f"--launchd is for the Waterline login item only (mac/install.sh): {e}")

try:
    import bench
except Exception as e:                    # e.g. a library missing after the venv changed
    if LAUNCHD_SOCK is None:
        raise
    fail_waiting(LAUNCHD_SOCK, f"{type(e).__name__}: {e}")
    sys.exit(1)

ROOT = bench.ROOT
WEB = ROOT / "web"
APP_ID = "waterline-ai-evade-bench"
DEFAULT_PORT = 8800
MAX_BODY = 6 * 1024 * 1024          # a 4 MB file is ~5.4 MB as base64
MAX_SAMPLE = 4 * 1024 * 1024
TOKEN = secrets.token_urlsafe(32)
BOOT = secrets.token_hex(8)          # changes every start: an open page sees the restart and asks for a reload
ROOT_ID = hashlib.sha256(str(ROOT).encode()).hexdigest()[:16]   # tells this copy from another Waterline
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2",
         ".svg": "image/svg+xml", ".png": "image/png"}
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
EVENT_PREFIX = "@@bench "

# what each button runs (the same flags /bench uses)
JOBS = {
    "plain":   ("Run everything new", lambda s: []),
    "recheck": ("Re-check passed results", lambda s: ["--recheck"]),
    "run":     ("Run {s}", lambda s: ["--only", s]),
    "rerun":   ("Run {s} again", lambda s: ["--only", s, "--rerun"]),
}
QUICK = {
    "status":   ("Sapling status", lambda s: ["--status"]),
    "summary":  ("Summary", lambda s: ["--summary"]),
    "estimate": ("Cost estimate", lambda s: ["--estimate"]),
    "table":    ("Round table for {s}", lambda s: ["--table", s]),
}
OPTIONS = {   # page setting -> (flag, type, lowest, highest)
    "topk": ("--top-k", int, 1, 20),
    "retries": ("--fact-retries", int, 0, 10),
    "threshold": ("--threshold", float, bench.MIN_THRESHOLD, bench.MAX_THRESHOLD),   # the pass line, 0.1-0.5
}


class Refused(Exception):
    def __init__(self, msg, status=HTTPStatus.BAD_REQUEST, **extra):
        super().__init__(msg)
        self.status = status
        self.extra = extra


# ---------------------------------------------------------------- run feed

class Feed:
    """Everything the page shows about runs, in order. Each item: {seq, job, type, data};
    type is job_start, line (a line bench.py printed), event (an @@bench line) or job_end."""

    def __init__(self):
        self.items = []
        self.seq = 0
        self.cond = threading.Condition()
        self.job = None
        self.proc = None
        self.count = 0

    def push(self, kind, data, job_id=0):
        with self.cond:
            self.seq += 1
            if job_id == 0:
                job_id = self.job["id"] if self.job else None
            self.items.append({"seq": self.seq, "job": job_id, "type": kind, "data": data})
            if len(self.items) > 8000:
                del self.items[:2000]
            self.cond.notify_all()

    def wait_since(self, seq, timeout):
        with self.cond:
            if self.seq <= seq:
                self.cond.wait(timeout)
            return [i for i in self.items if i["seq"] > seq]

    def busy(self):
        """True from the start of a run until its last line has been read and its end announced."""
        return self.job is not None and not self.job.get("closed")

    def job_items(self):
        with self.cond:
            if not self.job:
                return []
            return [i for i in self.items if i["job"] == self.job["id"]]


FEED = Feed()
START_LOCK = threading.Lock()
ACTIVITY = {"open": 0, "last": time.monotonic()}   # connections in flight (an open page's live feed is one)
ACTIVITY_LOCK = threading.Lock()
ADD_LOCK = threading.Lock()


def bench_cmd(args):
    return [sys.executable, "-u", str(ROOT / "bench.py"), *args]


def shown_cmd(args):
    return "./run.sh" + "".join(" " + shlex.quote(a) for a in args)


def child_env():
    # progress bars off: they are noise in the page, and a library writing one to a closed pipe can hang
    return {**os.environ, "BENCH_EVENTS": "1", "PYTHONUNBUFFERED": "1",
            "TOKENIZERS_PARALLELISM": "false", "TQDM_DISABLE": "1", "HF_HUB_DISABLE_PROGRESS_BARS": "1",
            "TRANSFORMERS_VERBOSITY": "error", "TRANSFORMERS_NO_ADVISORY_WARNINGS": "1"}


def say(*a):
    """print() that survives a closed Terminal window (stopping must still happen after it)."""
    try:
        print(*a, flush=True)
    except (OSError, ValueError):
        sys.stdout = open(os.devnull, "w")    # the window is gone: stop trying (and exit cleanly)


def run_lock_free():
    """False while a run started from the terminal or the chat holds bench.py's run lock."""
    try:
        with open(bench.RUN_LOCK, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(fh, fcntl.LOCK_UN)
        return True
    except BlockingIOError:
        return False
    except OSError:
        return True


def clean(line):
    return ANSI_RE.sub("", line.split("\r")[-1]).rstrip()


def start_job(label, args, sample=None):
    with START_LOCK:
        if FEED.busy():
            raise Refused("A run is already going. Wait for it to finish, or press Stop.",
                          HTTPStatus.CONFLICT)
        if not run_lock_free():
            raise Refused("A run started from the terminal or the chat is going. This page can't stop "
                          "it; start this one when it finishes.", HTTPStatus.CONFLICT)
        FEED.count += 1
        job = {"id": FEED.count, "label": label, "cmd": shown_cmd(args), "sample": sample,
               "started": time.time(), "ended": None, "code": None, "stopping": False}
        proc = subprocess.Popen(bench_cmd(args), cwd=ROOT, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True,
                                encoding="utf-8", errors="replace", bufsize=1, env=child_env(),
                                start_new_session=True)
        FEED.job, FEED.proc = job, proc
        FEED.push("job_start", job)
        threading.Thread(target=_pump, args=(proc, job), daemon=True).start()
        return job


def _pump(proc, job):
    broken = False
    try:
        for raw in proc.stdout:
            line = clean(raw)
            if line.startswith(EVENT_PREFIX):
                try:
                    ev = json.loads(line[len(EVENT_PREFIX):])
                except ValueError:
                    continue
                if ev.get("kind") == "quota":
                    QUOTA.update_from(ev)
                FEED.push("event", ev, job["id"])
            elif line:
                FEED.push("line", line, job["id"])
    except Exception as e:
        # Reading the run's output failed. Close the pipe so it can't block writing to it: its next
        # write fails, and bench.py takes that as a stop (next safe point). Kill it if it doesn't stop.
        broken = True
        say(f"  lost the run's output ({type(e).__name__}); stopping it")
        try:
            proc.stdout.close()
        except Exception:
            pass
    finally:
        try:
            job["code"] = proc.wait(timeout=120 if broken else None)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            job["code"] = proc.wait()
        job["stopped"] = job["stopping"]     # any ending after Stop reads as stopped, not as an error
        job["ended"] = time.time()
        FEED.push("job_end", job, job["id"])
        job["closed"] = True                 # last: the next run can't start before this one is announced
        QUOTA.stale()


def stop_job():
    proc, job = FEED.proc, FEED.job
    if not FEED.busy():
        raise Refused("Nothing is running.", HTTPStatus.CONFLICT)
    if job["stopping"]:
        return False                           # one Stop per run: a second one would cut it short
    job["stopping"] = True
    try:
        os.killpg(proc.pid, signal.SIGINT)     # bench.py catches it and stops at a checkpoint
    except ProcessLookupError:
        return True

    def escalate():
        # bench.py stops at its next safe point (after the rewrite in progress, before the next
        # Sapling call). A long rewrite can take a minute. After 60 s, ask again (stop now, but
        # after any write in progress); 15 s later, SIGTERM (same); 10 s later, kill it.
        for wait, sig in ((60, signal.SIGINT), (15, signal.SIGTERM), (10, signal.SIGKILL)):
            for _ in range(wait * 4):
                if proc.poll() is not None:
                    return
                time.sleep(0.25)
            try:
                os.killpg(proc.pid, sig)
            except ProcessLookupError:
                return
    threading.Thread(target=escalate, daemon=True).start()
    return True


def run_quick(action, sample, flags=()):
    label, make = QUICK[action]
    args = make(sample) + list(flags)
    try:
        r = subprocess.run(bench_cmd(args), cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=180, env=child_env(),
                           stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise Refused(f"{shown_cmd(args)} took longer than 3 minutes.", HTTPStatus.GATEWAY_TIMEOUT)
    lines, events = [], []
    for raw in (r.stdout + r.stderr).splitlines():
        line = clean(raw)
        if line.startswith(EVENT_PREFIX):
            try:
                ev = json.loads(line[len(EVENT_PREFIX):])
            except ValueError:
                continue
            events.append(ev)
            if ev.get("kind") == "quota":
                QUOTA.update_from(ev)
        else:
            lines.append(line)
    while lines and not lines[-1]:
        lines.pop()
    return {"label": label.format(s=sample), "cmd": shown_cmd(args), "code": r.returncode,
            "lines": lines, "events": events}


# ---------------------------------------------------------------- Sapling credits

def env_key():
    """The key from the environment or .env, read fresh each time (never printed, never sent
    anywhere but Sapling)."""
    if os.environ.get("SAPLING_API_KEY"):
        return os.environ["SAPLING_API_KEY"]
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            k, _, v = line.strip().partition("=")
            if k.strip() == "SAPLING_API_KEY":
                return v.strip().strip('"').strip("'")
    return None


def claude_key_present():
    """Whether an Anthropic key for the Claude rewriter is set. The key itself is never read out
    of this function, sent to the page or used here: only bench.py uses it, for Anthropic."""
    if os.environ.get(bench.CLAUDE_KEY_NAME):
        return True
    p = ROOT / ".env"
    if p.exists():
        for line in p.read_text().splitlines():
            k, _, v = line.strip().partition("=")
            if k.strip() == bench.CLAUDE_KEY_NAME and v.strip().strip('"').strip("'"):
                return True
    return False


QUOTA_FIELDS = ("api_access", "blocked_reason", "message", "retry_after", "daily_limit",
                "used_today", "remaining_day", "resets_at", "monthly_quota", "used_month",
                "remaining_month", "month_start")


class Quota:
    """Sapling's /account/status (not billed), cached for 30 seconds."""

    def __init__(self):
        self.data, self.at, self.lock = None, 0.0, threading.Lock()

    def get(self, fresh=False):
        with self.lock:
            if self.data and not fresh and time.time() - self.at < 30:
                return self.data
            key = env_key()
            if not key:
                data = {"ok": False, "error": "No Sapling key found. Put SAPLING_API_KEY in .env "
                                              "(run ./setup.sh, or see README.md)."}
            else:
                raw = bench.account_status(key)
                if raw is None:
                    data = {"ok": False, "error": "Couldn't reach Sapling's account status. "
                                                  "Check the connection and try again."}
                else:
                    p = bench.parse_status(raw)
                    data = {"ok": True, **{k: p.get(k) for k in QUOTA_FIELDS}}
            data["checked"] = bench.now_iso()
            self.data, self.at = data, time.time()
            return data

    def update_from(self, ev):
        with self.lock:
            self.data = {"ok": True, **{k: ev.get(k) for k in QUOTA_FIELDS}, "checked": bench.now_iso()}
            self.at = time.time()

    def stale(self):
        with self.lock:
            self.at = 0.0


QUOTA = Quota()


# ---------------------------------------------------------------- samples and history (numbers only)

# only what the page shows: numbers, yes/no and a timestamp (no free-text columns such as human_review)
JUDGE_IDS = tuple(j["id"] for j in bench.judges.SPECS)
ROW_FIELDS = ("passed", "detector_pass", "rounds_used", "prob_start", "prob_final",
              "numbers_changed", "names_lost", "junk_fragments", "chars_used", "seconds_active",
              "timestamp", "rewriter", "rewriter_usd",
              *(f"{j}_{w}" for j in JUDGE_IDS for w in ("start", "final")))
_COUNTS = {}    # corpus file -> (mtime, size, words, chars): each text is read once, to count it


def _natural(name):
    m = bench.SAMPLE_NAME_RE.match(name)
    return (0, int(m.group(1)), "") if m else (1, 0, name)


def _num(v, kind=float):
    try:
        return kind(v)
    except (TypeError, ValueError):
        return None


def samples():
    prov = json.loads(bench.PROVENANCE.read_text()) if bench.PROVENANCE.exists() else {}
    rows = bench.read_rows(bench.CSV_PATH)
    stab = bench.read_rows(bench.STAB_PATH)
    corpus = {f.stem: f for f in bench.CORPUS.glob("*.txt")}
    names = sorted(corpus, key=_natural)
    out = []
    for name in names:
        f = corpus[name]
        st = f.stat()
        c = _COUNTS.get(f)
        if not c or c[:2] != (st.st_mtime_ns, st.st_size):
            text = f.read_text(encoding="utf-8", errors="replace")      # counted, never sent
            c = _COUNTS[f] = (st.st_mtime_ns, st.st_size, len(text.split()), len(text))
        e = prov.get(name) if isinstance(prov.get(name), dict) else None
        gaps = [k for k in ("model", "prompt") if not e or (e.get(k) or "not kept").strip().lower() == "not kept"]
        info = {"name": name, "words": c[2], "chars": c[3],
                "added": e.get("added") if e else None,
                "provenance": "missing" if e is None else ("partial" if gaps else "complete"),
                "paused": (bench.STATE_DIR / f"{name}.json").exists(),
                "runs": 0, "last": None, "rechecks": [], "output": False}
        mine = [r for r in rows if r["sample"] == name]
        if mine:
            last = mine[-1]
            info["runs"] = len(mine)
            info["last"] = {k: last.get(k, "") for k in ROW_FIELDS}
            info["output"] = _output_path(last.get("output_file")) is not None
            info["rechecks"] = [
                {"hours": _num(x["hours_since_pass"]), "ai_prob": _num(x["ai_prob"]),
                 "verdict": x["verdict"], "when": x["check_time"]}
                for x in stab if x["output_file"] == last.get("output_file")]
        out.append(info)
    return out


def _action_label(a):
    a = a or ""
    if a.startswith("score original"):
        return "original"
    if a.startswith("whole-doc"):
        return "whole document"
    if a.startswith("sentence rewrite"):
        return "top sentences"
    if a.startswith("re-score"):
        return "re-score"
    return ""


def history(name):
    """The latest run of a sample, round by round: scores and counts copied field by field.
    Rewritten sentences and the damage lists in the log are sample text and are left out."""
    if not bench.SAFE_NAME_RE.match(name or ""):
        raise Refused("Unknown sample.")
    logs = sorted((p for p in bench.LOG_DIR.glob(f"{name}__*.jsonl") if p.stem.rsplit("__", 1)[0] == name),
                  key=lambda p: p.stem, reverse=True)
    for log in logs:     # a run stopped before its first score logged nothing to show: use the one before
        h = _read_log(name, log)
        if any(r["ai_prob"] is not None for r in h["rounds"]):
            return h
    return {"sample": name, "run": None, "rounds": [], "config": {}, "final": None}


def _judges(d):
    """A log record's judge scores, copied number by number, for the judges this version knows."""
    if not isinstance(d, dict):
        return None
    out = {k: _num(d.get(k)) for k in JUDGE_IDS}
    return {k: v for k, v in out.items() if v is not None} or None


def _read_log(name, log):
    config, final, rounds = {}, None, []
    for line in log.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            s = json.loads(line)
        except ValueError:
            continue
        r = s.get("round")
        if r == "config":
            config = {"threshold": _num(s.get("threshold")), "max_rounds": _num(s.get("round_ceiling", s.get("max_rounds")), int),
                      "top_k": _num(s.get("top_k"), int),
                      "rewriter": _rewriter_name(s.get("rewriter_name"))}
        elif r == "final":
            fl = s.get("fact_lock_totals") or {}
            final = {"passed": s.get("passed") if s.get("passed") in ("yes", "no") else None,
                     "detector_pass": s.get("detector_pass") if s.get("detector_pass") in ("yes", "no") else None,
                     "seconds_active": _num(s.get("seconds_active")),
                     "usd": _num((s.get("claude_totals") or {}).get("usd")),
                     "judges_start": _judges(s.get("judges_start")),
                     "judges_final": _judges(s.get("judges_final")),
                     "fact_lock": {k: _num(fl.get(k), int) for k in
                                   ("accepted_first_try", "accepted_after_retry", "kept_original",
                                    "short_verbatim")}}
        else:
            fl = s.get("fact_lock") or {}
            rounds.append({
                "round": r if r in (0, "stability", None) or isinstance(r, int) else None,
                "noop": bool(s.get("rewriter_noop")),
                "action": _action_label(s.get("action")),
                "ai_prob": _num(s.get("ai_prob")), "chars": _num(s.get("chars"), int),
                "cum_chars": _num(s.get("cum_chars"), int),
                "changed_share": _num(s.get("word_change_share")),
                "rewritten": (_num(fl.get("accepted_first_try"), int) or 0)
                             + (_num(fl.get("accepted_after_retry"), int) or 0) if fl else None,
                "kept": _num(fl.get("kept_original"), int) if fl else None,
                "numbers_changed": _num(s.get("numbers_changed"), int),
                "names_lost": _num(s.get("names_lost"), int),
                "junk": _num(s.get("junk_fragments"), int),
                "rewrite_s": _num(s.get("rewrite_s")), "api_s": _num(s.get("api_s")),
                "judges": _judges(s.get("judges")),
            })
    return {"sample": name, "run": log.stem.rsplit("__", 1)[1], "config": config, "rounds": rounds,
            "final": final}


# ---------------------------------------------------------------- adding a sample

def _str_field(v, limit=2000):
    if v is None:
        return ""
    if not isinstance(v, str):
        raise Refused("Sample details must be text.")
    return v.strip()[:limit]


def _rewriter_name(v):
    """A rewriter name from a run log, if it has the shape of one (it's shown on the page); else t5."""
    if isinstance(v, str) and v not in bench.REWRITERS:
        server, _, model = v.partition(":")
        if bench.SERVER_NAME_RE.match(server) and bench.MODEL_ID_RE.match(model):
            return v
    return v if v in bench.REWRITERS else "t5"


def rewriters():
    """What the picker offers: the built-in rewriters, each local model server with the models
    it lists, and each cloud service with whether its key is set. Asking a server for its list
    sends no text."""
    return {**bench.rewriter_catalog(timeout=0.8), "claude_key": claude_key_present()}


def cloud_models(body):
    """The models one cloud service lists, when the person opens it in the picker. The service
    is asked with the bench's key for it; no text is sent."""
    name = body.get("server")
    sv = bench.local_servers().get(name) if isinstance(name, str) else None
    if not sv or not sv["cloud"]:
        raise Refused("Unknown service.")
    state, shown, _ = bench.server_models(sv, timeout=12.0, fresh=body.get("fresh") is True)
    return {"server": name, "label": sv["label"], "state": state, "models": shown,
            "dated": bool(bench._LIST_DATED.get(name))}


def change_servers(body):
    """Add or remove a local model server (rewriters.json). From the page, a server must be on
    this computer: one elsewhere would be sent the sentences being rewritten."""
    action = body.get("action")
    try:
        if action == "add":
            bench.save_server(body.get("name"), body.get("url"), body.get("label"))
        elif action == "remove":
            bench.remove_server(body.get("name"))
        else:
            raise Refused("Unknown button.")
    except ValueError as e:
        raise Refused(str(e))
    return rewriters()


def _options(body):
    flags = []
    opts = body.get("options") or {}
    if not isinstance(opts, dict):
        raise Refused("Bad run settings.")
    for k, (flag, kind, lo, hi) in OPTIONS.items():
        v = opts.get(k)
        if v in (None, ""):
            continue
        try:
            v = kind(v)
        except (TypeError, ValueError):
            raise Refused(f"Run setting {k} must be a number.")
        if not lo <= v <= hi:
            if k == "threshold":
                raise Refused(f"The pass line must be between {bench.pct(lo)} and {bench.pct(hi)}.")
            raise Refused(f"Run setting {k} must be between {lo} and {hi}.")
        flags += [flag, str(v)]
    rw = opts.get("rewriter")
    if rw not in (None, "", "t5"):
        if not isinstance(rw, str) or len(rw) > 240:
            raise Refused("Unknown rewriter.")
        try:
            spec = bench.resolve_rewriter(rw)
        except ValueError:
            raise Refused("Unknown rewriter.")
        if spec["kind"] == "claude" and not claude_key_present():
            raise Refused("The Claude rewriter needs an Anthropic key. Run ./setup.sh --key anthropic in Terminal.")
        sv = spec.get("server")
        if sv and sv["cloud"] and not bench.server_key(sv):
            raise Refused(f"{sv['label']} needs a key. Run ./setup.sh --key {sv['name']} in Terminal.")
        flags += ["--rewriter", rw]
    if opts.get("judges") is False:
        flags += ["--no-judges"]
    return flags


def add(body):
    f = body.get("file")
    if f:
        if not isinstance(f, dict):
            raise Refused("Bad file.")
        fname = Path(_str_field(f.get("name"), 200)).name
        fname = re.sub(r"[\x00-\x1f\x7f]", "", fname) or "dropped file"
        if Path(fname).suffix.lower() not in (".txt", ".md"):
            raise Refused(f"{fname} isn't a .txt or .md file. Save the text as .txt and drop that.")
        try:
            data = base64.b64decode(f.get("b64") or "", validate=True)
        except (ValueError, TypeError):
            raise Refused("The file didn't arrive in one piece. Try again.")
        added_from = fname
    else:
        text = body.get("text")
        if not isinstance(text, str):
            raise Refused("Paste a sample or drop a file first.")
        data = text.encode("utf-8")
        added_from = "pasted into the web page"
    if len(data) > MAX_SAMPLE:
        raise Refused("That sample is over 4 MB. Split it into smaller samples.")
    fields_in = body.get("fields") or {}
    if not isinstance(fields_in, dict):
        raise Refused("Bad sample details.")
    fields = {k: _str_field(fields_in.get(k), 50_000 if k in ("prompt", "notes") else 2000)
              for k in bench.PROV_FIELDS}
    name = _str_field(body.get("name"), 40) or None
    flags = _options(body)
    with ADD_LOCK:
        try:
            added = bench.add_bytes(data, added_from, name, fields)
        except bench.AddRefused as e:
            msg = str(e).replace(f" Run it with: ./run.sh --only {e.existing}", "") if e.existing else str(e)
            if not f:  # pasted text: "pasted into the web page is empty" reads oddly on the page
                msg = msg.replace(added_from, "This text", 1)
            raise Refused(msg, HTTPStatus.CONFLICT if e.existing else HTTPStatus.BAD_REQUEST,
                          existing=e.existing)
    del added["sha256"]
    FEED.push("event", {"kind": "added", "sample": added["name"], "words": added["words"],
                        "chars": added["chars"]})
    job, note = None, None
    if body.get("run", True):
        try:
            job = start_job(f"Run {added['name']}", ["--only", added["name"], *flags], added["name"])
        except Refused:
            where = ("a run is already going on this page" if FEED.busy()
                     else "a run started from the terminal or the chat is going")
            note = f"{added['name']} is added but hasn't started: {where}. Press Run on its card when that run finishes."
    return {"ok": True, "added": added, "job": job, "note": note}


def _output_path(rel):
    """results/<rel> if it is a final text in results/outputs/ that exists, else None."""
    if not isinstance(rel, str) or not rel:
        return None
    p = (bench.RESULTS / rel).resolve()
    if p.parent != bench.OUT_DIR.resolve() or p.suffix != ".txt" or not p.is_file():
        return None
    return p


def _final_file(name):
    """The final text of the sample's latest finished run, or Refused."""
    rows = [r for r in bench.read_rows(bench.CSV_PATH) if r.get("sample") == name]
    p = _output_path(rows[-1].get("output_file")) if rows else None
    if p is None:
        raise Refused(f"{name} has no final text yet. It's saved when a run finishes.")
    return p


def final_text(name):
    """The final text itself, for "On this page". Only ever sent when the person asks for it."""
    p = _final_file(name)
    text = p.read_text(encoding="utf-8", errors="replace")
    return {"file": f"results/outputs/{p.name}", "text": text, "words": len(text.split()), "chars": len(text)}


def open_final_text(name):
    """Open the final text of the sample's latest finished run in TextEdit. Only the file's name
    comes back; the text goes from the file to the editor."""
    p = _final_file(name)
    shown = f"results/outputs/{p.name}"
    try:   # read-only, so an edit in the editor can't change the recorded result (re-checks score this file)
        p.chmod(p.stat().st_mode & ~0o222)
    except OSError:
        pass
    if sys.platform == "darwin":
        cmd, app = ["open", "-e", str(p)], "TextEdit"
    elif sys.platform.startswith("linux"):
        cmd, app = ["xdg-open", str(p)], "your text editor"
    else:
        raise Refused(f"Open it from the bench folder: {shown}")
    try:
        r = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        r = None
    if r is None or r.returncode != 0:
        raise Refused(f"Couldn't open it. It's in the bench folder: {shown}")
    return {"file": shown, "app": app}


# ---------------------------------------------------------------- HTTP

def _known_sample(s):
    if not isinstance(s, str) or not bench.SAFE_NAME_RE.match(s) or not (bench.CORPUS / f"{s}.txt").exists():
        raise Refused("Unknown sample.")
    return s


class Handler(BaseHTTPRequestHandler):
    server_version = "Waterline"
    sys_version = ""

    def log_message(self, fmt, *a):      # quiet: requests never reach the terminal
        pass

    timeout = 60     # a connection that goes quiet is dropped (the live feed writes every 15 s)

    # ---- guards
    def _host_ok(self):
        return self.headers.get("Host", "") in self.server.allowed_hosts

    def _get_ok(self, path):
        """Data requests from another website are refused (it couldn't read the answer anyway, but it
        could make this server call Sapling or reread the corpus)."""
        if not path.startswith("/api/"):
            return True
        site = self.headers.get("Sec-Fetch-Site")
        origin = self.headers.get("Origin")
        return (not site or site in ("same-origin", "none")) and (not origin or origin in self.server.allowed_origins)

    def _post_ok(self):
        origin = self.headers.get("Origin")
        if origin and origin not in self.server.allowed_origins:
            return False
        return secrets.compare_digest(self.headers.get("X-Waterline-Token", ""), TOKEN)

    # ---- replies
    def _security_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")

    def _json(self, obj, status=HTTPStatus.OK):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    def _error(self, status, msg, **extra):
        self._json({"ok": False, "error": msg, **extra}, status)

    def _static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents or not target.is_file() or target.suffix not in TYPES:
            return self._error(HTTPStatus.NOT_FOUND, "Not found.")
        body = target.read_bytes()
        if target.name == "index.html":
            body = body.replace(b"__WATERLINE_TOKEN__", TOKEN.encode())
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", TYPES[target.suffix])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if target.suffix in (".html", ".js", ".css")
                         else "max-age=86400")
        if target.suffix == ".html":
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self'; style-src 'self'; font-src 'self'; "
                             "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
                             "form-action 'none'; frame-ancestors 'none'")
        self._security_headers()
        self.end_headers()
        self.wfile.write(body)

    # ---- GET
    def do_GET(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "Open this page at http://127.0.0.1.")
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if not self._get_ok(url.path):
            return self._error(HTTPStatus.FORBIDDEN, "Open this page at http://127.0.0.1.")
        try:
            if url.path == "/api/ping":
                return self._json({"app": APP_ID, "root": ROOT_ID})
            if url.path == "/api/state":
                return self._json({"ok": True, "boot": BOOT, "busy": FEED.busy(), "job": FEED.job,
                                   "items": FEED.job_items(), "seq": FEED.seq,
                                   "samples": samples(), "quota": QUOTA.data,
                                   "claude_key": claude_key_present()})
            if url.path == "/api/samples":
                return self._json({"ok": True, "samples": samples(), "busy": FEED.busy()})
            if url.path == "/api/rewriters":
                return self._json({"ok": True, **rewriters()})
            if url.path == "/api/quota":
                return self._json(QUOTA.get(fresh=q.get("fresh", ["0"])[0] == "1"))
            if url.path == "/api/history":
                return self._json({"ok": True, **history(q.get("sample", [""])[0])})
            if url.path == "/api/stream":
                return self._stream(q)
            if url.path.startswith("/api/"):
                return self._error(HTTPStatus.NOT_FOUND, "Not found.")
            return self._static(url.path)
        except Refused as e:
            return self._error(e.status, str(e), **e.extra)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:                       # never a traceback in the page
            say(f"  page error on GET {url.path}: {type(e).__name__}: {e}")
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong on the bench server.")

    def _stream(self, q):
        try:
            seq = int(self.headers.get("Last-Event-ID") or q.get("since", ["0"])[0])
        except ValueError:
            seq = 0
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self._security_headers()
        self.end_headers()
        # first message on every (re)connect: which server start this is (no id, so the place is kept)
        self.wfile.write(f"retry: 2000\ndata: {json.dumps({'type': 'hello', 'boot': BOOT})}\n\n".encode())
        self.wfile.flush()
        while not self.server.closing:
            items = FEED.wait_since(seq, 15)
            if items:
                for it in items:
                    self.wfile.write(f"id: {it['seq']}\ndata: {json.dumps(it)}\n\n".encode("utf-8"))
                    seq = it["seq"]
            else:
                self.wfile.write(b": keep-alive\n\n")
            self.wfile.flush()

    # ---- POST
    def do_POST(self):
        if not self._host_ok():
            return self._error(HTTPStatus.FORBIDDEN, "Open this page at http://127.0.0.1.")
        if not self._post_ok():
            return self._error(HTTPStatus.FORBIDDEN, "This page is out of date. Reload it.")
        url = urlparse(self.path)
        try:
            raw_len = (self.headers.get("Content-Length") or "0").strip()
            if not (raw_len.isascii() and raw_len.isdigit()):
                raise Refused("Bad request.")
            n = int(raw_len)
            if n > MAX_BODY:
                raise Refused("That's too big to send. Keep samples under 4 MB.",
                              HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                raise Refused("Expected JSON.")
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
            except ValueError:
                raise Refused("Expected JSON.")
            if not isinstance(body, dict):
                raise Refused("Expected JSON.")
            if url.path == "/api/add":
                return self._json(add(body))
            if url.path == "/api/run":
                action = body.get("action")
                if action not in JOBS:
                    raise Refused("Unknown button.")
                sample = _known_sample(body.get("sample")) if action in ("run", "rerun") else None
                label, make = JOBS[action]
                flags = _options(body) if action != "recheck" else []
                job = start_job(label.format(s=sample), make(sample) + flags, sample)
                return self._json({"ok": True, "job": job})
            if url.path == "/api/quick":
                action = body.get("action")
                if action not in QUICK:
                    raise Refused("Unknown button.")
                sample = _known_sample(body.get("sample")) if action == "table" else None
                flags = _options(body) if action == "estimate" else []
                return self._json({"ok": True, **run_quick(action, sample, flags)})
            if url.path == "/api/stop":
                return self._json({"ok": True, "sent": stop_job()})
            if url.path == "/api/servers":
                return self._json({"ok": True, **change_servers(body)})
            if url.path == "/api/models":
                return self._json({"ok": True, **cloud_models(body)})
            if url.path == "/api/final":
                return self._json({"ok": True, **final_text(_known_sample(body.get("sample")))})
            if url.path == "/api/open":
                return self._json({"ok": True, **open_final_text(_known_sample(body.get("sample")))})
            raise Refused("Not found.", HTTPStatus.NOT_FOUND)
        except Refused as e:
            return self._error(e.status, str(e), **e.extra)
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as e:
            say(f"  page error on POST {url.path}: {type(e).__name__}: {e}")
            return self._error(HTTPStatus.INTERNAL_SERVER_ERROR, "Something went wrong on the bench server.")


class IdleQuit(Exception):
    """Nothing open and no run going for --quit-when-idle seconds."""


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port, sock=None):
        super().__init__(("127.0.0.1", port), Handler, bind_and_activate=sock is None)
        if sock is not None:             # launchd already bound and listens on it
            self.socket.close()
            self.socket = sock
            self.server_address = sock.getsockname()
            port = self.server_address[1]
            self.server_name, self.server_port = "127.0.0.1", port   # what server_bind would set
        self.closing = False
        self.idle_after = 0          # seconds; 0 = never quit when idle
        self.idle_quit = False
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self.allowed_origins = {f"http://{h}" for h in self.allowed_hosts}

    def get_request(self):
        # a socket from launchd is non-blocking, and on macOS an accepted connection inherits that:
        # the request handler needs it blocking
        conn, addr = self.socket.accept()
        conn.setblocking(True)
        return conn, addr

    # Counted from the moment of accept until the handler thread finishes, so the idle check below
    # (which runs on this same serving thread, between accepts) never misses a connection.
    def process_request(self, request, client_address):
        with ACTIVITY_LOCK:
            ACTIVITY["open"] += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._done_one()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._done_one()

    @staticmethod
    def _done_one():
        with ACTIVITY_LOCK:
            ACTIVITY["open"] -= 1
            ACTIVITY["last"] = time.monotonic()

    def service_actions(self):
        """Called by serve_forever between requests: quit once nothing has been open for idle_after
        seconds and no run is going. A connection that arrives meanwhile stays queued on the socket,
        and under launchd the next start answers it."""
        if not self.idle_after:
            return
        with ACTIVITY_LOCK:
            quiet = ACTIVITY["open"] == 0 and time.monotonic() - ACTIVITY["last"] >= self.idle_after
        if quiet and not FEED.busy():
            self.idle_quit = True
            raise IdleQuit()

    def handle_error(self, request, client_address):
        # a browser tab closing mid-request is normal: no traceback in the Terminal window
        exc = sys.exc_info()[1]
        if not isinstance(exc, (ConnectionError, TimeoutError)):
            say(f"  page connection error: {type(exc).__name__}")


def probe(port):
    """None if nothing listens on the port; "this" if it is this project's Waterline; else "taken"
    (another app, or Waterline from another folder, such as a test copy)."""
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()
    except OSError:
        return None
    try:
        # generous: under launchd a start can be held back up to 10 s after a quick exit
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/ping", timeout=12) as r:
            d = json.loads(r.read())
        return "this" if d.get("app") == APP_ID and d.get("root") == ROOT_ID else "taken"
    except Exception:
        return "taken"






def main():
    ap = argparse.ArgumentParser(description="Waterline: the local web page for the AI Evade Bench.")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT, help=f"port (default {DEFAULT_PORT})")
    ap.add_argument("--no-open", action="store_true", help="don't open the browser")
    ap.add_argument("--quit-when-idle", type=int, default=None, metavar="SECONDS",
                    help="quit after this long with no page open and no run going "
                         "(default: never; 600 with --launchd)")
    ap.add_argument("--launchd", action="store_true",
                    help="started by macOS on demand (mac/install.sh); not for typing in a terminal")
    args = ap.parse_args()
    idle = args.quit_when_idle if args.quit_when_idle is not None else (600 if args.launchd else 0)
    if idle and idle < 10:
        sys.exit("--quit-when-idle needs at least 10 seconds.")

    server = None
    if args.launchd:
        try:
            server = Server(DEFAULT_PORT, sock=LAUNCHD_SOCK)
        except Exception as e:
            fail_waiting(LAUNCHD_SOCK, f"{type(e).__name__}: {e}")
            sys.exit(1)
        args.no_open = True
    for port in ([] if server else range(args.port, args.port + 10)):
        found = probe(port)
        if found == "this":
            url = f"http://127.0.0.1:{port}/"
            print(f"Waterline is already running at {url}")
            if not args.no_open:
                webbrowser.open(url)
            return
        if found:
            continue
        try:
            server = Server(port)
            break
        except OSError:
            continue
    if server is None:
        sys.exit(f"Ports {args.port}-{args.port + 9} are all taken. Try ./run.sh ui --port 9000")

    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Waterline is running at {url}\nOnly this Mac can open it. Leave this window open while "
          f"you use the page; press Ctrl+C here to stop it.", flush=True)
    if not args.no_open:
        threading.Timer(0.6, webbrowser.open, args=(url,)).start()
    server.idle_after = idle

    closing = []

    def shutdown(*_):
        if not closing:              # once: a second Ctrl+C mustn't cut the run's clean stop short
            closing.append(True)
            raise KeyboardInterrupt
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, shutdown)
    try:
        server.serve_forever(poll_interval=0.5)
    except (KeyboardInterrupt, IdleQuit):
        pass
    finally:
        # Stop the run first, print after: if the Terminal window was closed, printing fails.
        server.closing = True
        proc = FEED.proc
        if FEED.busy():
            for sig, wait in ((signal.SIGINT, 20), (signal.SIGTERM, 10), (signal.SIGKILL, 0)):
                if sig == signal.SIGINT:
                    # if the page's Stop was already sent, a second SIGINT would cut the run short
                    if not FEED.job["stopping"]:
                        FEED.job["stopping"] = True
                        try:
                            os.killpg(proc.pid, sig)
                        except ProcessLookupError:
                            break
                    say("Stopping the run in progress (it is checkpointed; run it again to continue)...")
                else:
                    try:
                        os.killpg(proc.pid, sig)
                    except ProcessLookupError:
                        break
                try:
                    proc.wait(timeout=wait or None)
                    break
                except subprocess.TimeoutExpired:
                    continue
        server.server_close()
        say("Waterline stopped: nothing was open." if server.idle_quit else "Waterline stopped.")


if __name__ == "__main__":
    main()
