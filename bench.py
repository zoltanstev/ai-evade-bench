#!/usr/bin/env python3
"""AI Evade Bench: how many rewrite rounds (and how much Sapling quota and time)
it takes to turn an AI-generated sample into text Sapling's detector reads as
human, whether that pass holds on re-scoring, and what the rewrites cost in
content (numbers changed, proper nouns lost).

Procedure per sample (see docs/METHOD.md):
  round 0   score the original
  round 1   whole-document rewrite, re-score
  round 2+  rewrite the top-k highest-probability sentences, re-score
            (whole-document rewrite again if sentence scores are unavailable)
  stop      when ai_prob < --threshold (the pass line, 50% by default, 10% to 50%), after
            5 rounds in a row without a new lowest score, or at the 50-round ceiling.
            A run that doesn't reach the line keeps its lowest-scoring version.
  stability re-score the final text --stability-repeats times (only if it passed)

Rewrites go through the fact lock (rewriter section): any rewritten sentence that changes a
number, a number word or one of the original's proper nouns, or adds junk, is generated again
or left as it was. Nothing adds mistakes on purpose. What counts as a fact or as damage is
defined once, in the facts section.

The rewriter is the T5 paraphraser on this computer unless --rewriter picks another: Claude
(opus, sonnet or haiku), a model of your own in a local model app (ollama:MODEL,
lmstudio:MODEL, or a server from rewriters.json), or a model at another cloud service
(openai:MODEL, gemini:MODEL, openrouter:MODEL). A cloud rewriter is sent the sentences being
rewritten, with a key of the bench's own for that service (BENCH_ANTHROPIC_API_KEY,
BENCH_OPENAI_API_KEY and so on in .env), and nothing else is. A local model app runs on this
computer, so nothing more leaves it. Whichever rewrites, the same fact lock checks every
rewritten sentence.

Judges (judges.py) are free AI detectors that run on this computer. They score the original,
every round and the final text, but never pick what gets rewritten: Sapling alone steers.

Everything is in this one file, apart from the judges. Sections, in order: settings, quota,
scoring, rewriting steps, facts, rewriter (fact-locked T5, Claude, or a local or cloud model), judges,
rewrite measures,
corpus/provenance, results files, the per-sample run, modes (estimate, summary, table, recheck),
main.

Privacy: nothing printed to the terminal contains sample text. The screen shows scores, counts
and status only. Lists of what was damaged, and every rewritten sentence, are kept in the
run log (results/logs/), and the texts in corpus/ and results/outputs/. The local web page
(ui.py, `./run.sh ui`) runs this same file and reads the same counts-only output. With a
Claude rewriter, the sentences being rewritten also go to Anthropic; the judges send nothing.
"""
import argparse
import contextlib
import csv
import fcntl
import hashlib
import json
import os
import re
import signal
import sys
import threading
import time
import unicodedata
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

# The web page's Stop can arrive while the libraries below are still importing, and a server started
# in the background hands its runs SIGINT set to "ignore". Catch it from this line on; main() turns
# it into a normal stop once everything is loaded.
_EARLY_STOP = []
if os.environ.get("BENCH_EVENTS") == "1":
    signal.signal(signal.SIGINT, lambda *_: _EARLY_STOP.append(True))

import httpx  # noqa: E402

import judges  # noqa: E402  (the free local detectors; nothing heavy loads until a run uses them)

ROOT = Path(__file__).resolve().parent
CORPUS = ROOT / "corpus"
PROVENANCE = CORPUS / "provenance.json"
RESULTS = ROOT / "results"
CSV_PATH = RESULTS / "results.csv"
STAB_PATH = RESULTS / "stability.csv"
OUT_DIR = RESULTS / "outputs"
LOG_DIR = RESULTS / "logs"
STATE_DIR = RESULTS / "state"

API = "https://api.sapling.ai/api/v1"
DETECT_URL = f"{API}/aidetect"
STATUS_URL = f"{API}/account/status"

MAX_SLEEP = 300            # sleep-and-retry for waits up to 5 min; longer waits stop the run
COST_MARGIN = 1.05         # rewrites usually lengthen text a little
ROUND_CEILING = 50         # the most rounds a run can take: a cap on spending, not a setting
STALL_ROUNDS = 5           # this many rounds in a row without a new lowest score stops a run
DOC_TRIAL_DAILY = 50_000   # documented free-trial defaults, used ONLY by --estimate
DOC_TRIAL_MONTHLY = 250_000

CSV_COLUMNS = [
    # main columns
    "sample", "passed", "rounds_used", "prob_start", "prob_final",
    "numbers_changed", "names_lost", "chars_used", "timestamp",
    # extras
    "detector_pass", "seconds_active", "sent_mode", "stability_probs",
    "stable_now", "detector_version", "provenance_complete", "human_review",
    "output_file",
    # added later (existing rows are migrated with these left blank)
    "junk_fragments", "noop_rounds", "notes",
    "rewriter", "rewriter_usd", *[f"{j['id']}_{w}" for j in judges.SPECS for w in ("start", "final")],
]
STAB_COLUMNS = ["sample", "output_file", "check_time", "hours_since_pass",
                "ai_prob", "verdict", "detector_version", "chars_used"]


class StopRun(Exception):
    """Clean stop: quota, rate limit, key problem or the user's stop. The message says why."""


STOP = {"asked": False, "force": False, "crit": 0}


def _ask_stop(signum, frame):
    """First Ctrl+C (or the web page's Stop): finish the current step, then stop before the next
    Sapling call, so nothing is half-written. A second Ctrl+C stops at once, after any write in
    progress (whole_write). (A KeyboardInterrupt raised mid-step can be swallowed by library code
    while the model loads; a flag can't.)"""
    if STOP["asked"]:
        return _force_stop(signum, frame)
    STOP["asked"] = True
    print("\nStop asked: stopping at the next safe point (press Ctrl+C again to stop at once).", flush=True)
    event("stopping")


def _force_stop(signum, frame):
    """Second Ctrl+C, or SIGTERM (the web page's last resort): stop now, but never in the middle of
    writing a checkpoint, a results row or a log line."""
    STOP["asked"] = True
    if STOP["crit"]:
        STOP["force"] = True
    else:
        raise KeyboardInterrupt


@contextlib.contextmanager
def whole_write():
    """Checkpoints, results rows and log lines are written whole: a forced stop waits for the end."""
    STOP["crit"] += 1
    try:
        yield
    finally:
        STOP["crit"] -= 1
        if not STOP["crit"] and STOP["force"]:
            STOP["force"] = False
            raise KeyboardInterrupt


def check_stop():
    if STOP["asked"]:
        raise StopRun("stopped by you")


def nap(seconds):
    """time.sleep that wakes at once for a stop (a retry wait can be minutes long)."""
    end = time.monotonic() + seconds
    while (left := end - time.monotonic()) > 0:
        check_stop()
        time.sleep(min(1.0, left))
    check_stop()


def now_iso():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def fmt_secs(s):
    s = int(s)
    if s >= 3600:
        return f"{s // 3600}h{(s % 3600) // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m{s % 60:02d}s"
    return f"{s}s"


EVENTS = os.environ.get("BENCH_EVENTS") == "1"


def event(kind, **data):
    """One machine-readable progress line for the local web page (ui.py sets BENCH_EVENTS=1).
    Scores, counts and names of samples only: never sample text."""
    if EVENTS:
        print("@@bench " + json.dumps({"kind": kind, **data}), flush=True)


class _SafeStream:
    """stdout/stderr of a run started by the web page. If the page's server goes away (its Terminal
    window closed), writes to the pipe fail: the run then stops at its next safe point, instead of
    crashing mid-step or hanging on a library's output lock."""

    def __init__(self, stream):
        self._s = stream
        self._lost = False

    def write(self, data):
        if not self._lost:
            try:
                return self._s.write(data)
            except (OSError, ValueError):
                self._gone()
        return len(data)

    def flush(self):
        if not self._lost:
            try:
                self._s.flush()
            except (OSError, ValueError):
                self._gone()

    def _gone(self):
        self._lost = True
        STOP["asked"] = True

    def __getattr__(self, name):
        return getattr(self._s, name)


def watch_parent():
    """Web-page runs only: stop at the next safe point once the page's server is gone, even while
    nothing is being printed."""
    sys.stdout, sys.stderr = _SafeStream(sys.stdout), _SafeStream(sys.stderr)
    parent = os.getppid()

    def loop():
        while os.getppid() == parent:
            time.sleep(2)
        STOP["asked"] = True
    threading.Thread(target=loop, daemon=True).start()


REWRITER_ID = "fact-locked T5 (texthumanizer 1.1.3 model, prompt, sampling, cleanup)"
REWRITERS = {   # --rewriter: name -> what rewrites. price: USD per million tokens (input, output)
    "t5": {"label": "T5 paraphraser (on this computer)", "model": None, "cloud": False},
    "opus": {"label": "Claude Opus 5.5 (Anthropic cloud)", "model": "claude-opus-5-5", "cloud": True,
             "price": (4.00, 20.00), "fallbacks": True},
    "sonnet": {"label": "Claude Sonnet 5.5 (Anthropic cloud)", "model": "claude-sonnet-5-5", "cloud": True,
               "price": (2.00, 10.00), "fallbacks": True},
    "haiku": {"label": "Claude Haiku 5.5 (Anthropic cloud)", "model": "claude-haiku-5-5", "cloud": True,
              "price": (0.10, 0.50), "fallbacks": False},   # Haiku has no refusal fallback
}
ANTHROPIC_URL = "https://api.anthropic.com"
# Its own name on purpose: Claude Code and other tools read ANTHROPIC_API_KEY, and must never pick
# up (or bill) the bench's key, nor the bench theirs.
CLAUDE_KEY_NAME = "BENCH_ANTHROPIC_API_KEY"
for _spec in REWRITERS.values():
    _spec["kind"] = "claude" if _spec["cloud"] else "t5"

# A model of your own: any model app that answers the OpenAI chat format on this computer. A
# rewriter is then SERVER:MODEL, such as ollama:qwen3:4b. More servers go in rewriters.json
# (the page writes it; see docs/METHOD.md). An address on another computer is accepted only from
# that file, marked "remote": true, because the sentences being rewritten would be sent there.
LOCAL_SERVERS = {
    "ollama": {"label": "Ollama", "url": "http://127.0.0.1:11434/v1"},
    "lmstudio": {"label": "LM Studio", "url": "http://127.0.0.1:1234/v1"},
}
# Cloud model services that take the same chat format: a rewriter there is SERVICE:MODEL, such as
# openai:MODEL. The sentences being rewritten are sent to the service with a key of the bench's
# own. Each key has its own name in .env, one that other tools don't read (they read
# OPENAI_API_KEY and the like), and is only ever sent to the address written here: rewriters.json
# can't move a service. "tokens" is the service's name for the reply-length setting; "check" is
# an address that tells a good key from a bad one where the model list is open to everyone.
CLOUD_SERVICES = {
    "openai": {"label": "OpenAI", "url": "https://api.openai.com/v1", "key": "BENCH_OPENAI_API_KEY",
               "keys_at": "platform.openai.com/api-keys", "tokens": "max_completion_tokens"},
    "gemini": {"label": "Google Gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "key": "BENCH_GEMINI_API_KEY", "keys_at": "aistudio.google.com/apikey"},
    "openrouter": {"label": "OpenRouter", "url": "https://openrouter.ai/api/v1",
                   "key": "BENCH_OPENROUTER_API_KEY", "keys_at": "openrouter.ai/keys", "check": "/key"},
}
RESERVED_NAMES = ("anthropic", "claude")   # ./setup.sh --key anthropic is the Claude rewriter's key
REWRITERS_FILE = ROOT / "rewriters.json"
SERVER_NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,23}$")
MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def key_name(server):
    """The .env name of the key for a server in rewriters.json that asks for one ("key": true)."""
    return f"BENCH_{server.upper().replace('-', '_')}_API_KEY"


def env_value(name):
    """One setting: the environment first, then .env, read fresh each time (the page stays open
    while a key is added in Terminal). The value is never printed."""
    v = os.environ.get(name)
    if v:
        return v
    try:
        lines = (ROOT / ".env").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        k, sep, v = line.strip().partition("=")
        if sep and k.strip() == name:
            return v.strip().strip('"').strip("'") or None
    return None


def server_key(sv):
    """The key for a server that takes one, or None. Only ever sent to that server's address."""
    return env_value(sv["key"]) if sv.get("key") else None


def server_entry(name, url, label=None, remote=False, custom=True, key=None):
    """A checked server entry. ValueError says what's wrong, in words fit for the page."""
    from urllib.parse import urlsplit
    if (not isinstance(name, str) or not SERVER_NAME_RE.match(name) or name in REWRITERS
            or name in RESERVED_NAMES or (custom and name in CLOUD_SERVICES)):
        raise ValueError("A server name is 1 to 24 lowercase letters, digits, - or _, starting with a letter "
                         "(and not t5, opus, sonnet, haiku or the name of a cloud service).")
    if not isinstance(url, str) or len(url) > 300:
        raise ValueError("The address should look like http://127.0.0.1:1234/v1")
    try:
        u = urlsplit(url.strip())
        u.port   # raises ValueError on a bad port
    except ValueError:
        raise ValueError("The address should look like http://127.0.0.1:1234/v1")
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("The address should look like http://127.0.0.1:1234/v1")
    here = u.hostname in LOOPBACK_HOSTS
    if not here and not remote:
        raise ValueError(f"{u.hostname} isn't this computer. A server on another computer would be sent the "
                         f"sentences being rewritten, so it can only be added by hand in rewriters.json, "
                         f'with "remote": true.')
    if key and not here and u.scheme != "https":
        raise ValueError("A server on another computer that takes a key needs an https address.")
    path = u.path.rstrip("/") or "/v1"
    host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    clean = f"{u.scheme}://{host}{f':{u.port}' if u.port else ''}{path}"
    label = re.sub(r"[\x00-\x1f\x7f]", "", label).strip()[:40] if isinstance(label, str) else ""
    # cloud: a service somewhere else that takes a key (the built-in ones, or one added by hand)
    cloud = bool(key) and (not here or (not custom and name in CLOUD_SERVICES))
    return {"name": name, "label": label or name, "url": clean, "remote": not here or cloud, "custom": custom,
            "host": u.hostname, "key": key or None, "cloud": cloud}


def _file_servers():
    """The server entries in rewriters.json, as written (unchecked)."""
    try:
        data = json.loads(REWRITERS_FILE.read_text())
    except (OSError, ValueError):
        return []
    items = data.get("servers") if isinstance(data, dict) else None
    return [e for e in items if isinstance(e, dict)] if isinstance(items, list) else []


def local_servers():
    """{name: entry} for every usable server: the local model apps, then rewriters.json (which may
    replace a local app's address, and may add a server that takes a key with "key": true), then
    the cloud services, whose addresses are fixed. An entry that doesn't check out is left out."""
    out = {k: server_entry(k, v["url"], v["label"], custom=False) for k, v in LOCAL_SERVERS.items()}
    for e in _file_servers():
        try:
            n = e.get("name")
            out[n] = server_entry(n, e.get("url"), e.get("label"), remote=e.get("remote") is True,
                                  key=key_name(n) if e.get("key") is True and isinstance(n, str) else None)
        except ValueError:
            continue
    for k, v in CLOUD_SERVICES.items():
        out[k] = {**server_entry(k, v["url"], v["label"], remote=True, custom=False, key=v["key"]),
                  **{x: v[x] for x in ("keys_at", "tokens", "check") if x in v}}
    return out


def save_server(name, url, label=None):
    """Add or replace a server in rewriters.json. This computer only: a remote one goes in by hand."""
    entry = server_entry(name, url, label, remote=False)
    keep = [e for e in _file_servers() if e.get("name") != name]
    keep.append({"name": entry["name"], "label": entry["label"], "url": entry["url"]})
    _write_servers(keep)
    return entry


def remove_server(name):
    keep = [e for e in _file_servers() if e.get("name") != name]
    if len(keep) == len(_file_servers()):
        raise ValueError("No such server in rewriters.json.")
    _write_servers(keep)


def _write_servers(items):
    tmp = REWRITERS_FILE.with_name(REWRITERS_FILE.name + ".tmp")
    tmp.write_text(json.dumps({"servers": items}, indent=2) + "\n")
    os.replace(tmp, REWRITERS_FILE)


def resolve_rewriter(name):
    """What a --rewriter value means: a built-in rewriter, or SERVER:MODEL in a local model app
    or at a cloud service. ValueError says what's wrong."""
    if name in REWRITERS:
        return REWRITERS[name]
    server, _, model = name.partition(":") if isinstance(name, str) else ("", "", "")
    servers = local_servers()
    if not model or server not in servers:
        raise ValueError(f"Unknown rewriter {name!r}. Use t5, opus, sonnet or haiku, or SERVER:MODEL with one of "
                         f"these servers: {', '.join(servers)}. ./run.sh --rewriters lists what's available.")
    if not MODEL_ID_RE.match(model):
        raise ValueError("That model name has characters the bench doesn't accept.")
    sv = servers[server]
    where = f"on {sv['host']}" if sv["remote"] else "on this computer"
    return {"kind": "local", "cloud": sv["remote"], "model": model, "server": sv,
            "label": f"{model} at {sv['label']} (cloud)" if sv["cloud"] else f"{model} in {sv['label']} ({where})"}


# ---------------------------------------------------------------- quota

class Budget:
    """Characters we may still spend this run: the smallest of today's allowance,
    this month's allowance and --char-budget. None means no known cap."""

    def __init__(self, remaining_day=None, remaining_month=None, char_budget=None):
        self.remaining_day = remaining_day
        self.remaining_month = remaining_month
        self.char_budget = char_budget
        self.spent = 0

    def available(self):
        caps = [self.remaining_day, self.remaining_month]
        if self.char_budget is not None:
            caps.append(self.char_budget - self.spent)
        caps = [c for c in caps if c is not None]
        return max(0, min(caps)) if caps else None

    def charge(self, n):
        self.spent += n
        if self.remaining_day is not None:
            self.remaining_day -= n
        if self.remaining_month is not None:
            self.remaining_month -= n

    def observe_header(self, remaining):
        try:
            r = int(float(remaining))
        except (TypeError, ValueError):
            return
        self.remaining_day = r if self.remaining_day is None else min(self.remaining_day, r)


def account_status(key):
    """GET/POST /account/status (not billed). Returns the parsed JSON or None."""
    try:
        r = httpx.get(STATUS_URL, headers={"Authorization": f"Bearer {key}"}, timeout=30)
        if r.status_code != 200:
            r = httpx.post(STATUS_URL, json={"key": key}, timeout=30)
        if r.status_code == 200:
            return r.json()
        print(f"  account/status returned HTTP {r.status_code}: {r.text[:200]}")
    except httpx.HTTPError as e:
        print(f"  account/status failed: {e}")
    return None


def parse_status(s):
    trial = s.get("trial") or {}
    usage = s.get("usage") or {}
    day, used_day = trial.get("daily_limit_chars"), trial.get("chars_used_today")
    mq, used_m = usage.get("monthly_quota_chars"), usage.get("chars_this_month")
    return {
        "api_access": s.get("api_access"),
        "blocked_reason": s.get("blocked_reason"),
        "message": s.get("message"),
        "retry_after": s.get("retry_after"),
        "daily_limit": day, "used_today": used_day,
        "remaining_day": (day - used_day) if day is not None and used_day is not None else None,
        "resets_at": trial.get("resets_at"),
        "monthly_quota": mq, "used_month": used_m,
        "remaining_month": (mq - used_m) if mq is not None and used_m is not None else None,
        "month_start": usage.get("month_start"),
    }


def print_status(p):
    print(f"  api_access      : {p['api_access']}")
    if p["blocked_reason"] or p["message"]:
        print(f"  blocked/message : {p['blocked_reason']} {p['message'] or ''}")
    if p["retry_after"]:
        print(f"  retry_after     : {fmt_secs(p['retry_after'])}")
    if p["daily_limit"] is not None:
        print(f"  today           : {p['used_today']:,} / {p['daily_limit']:,} chars used "
              f"({p['remaining_day']:,} left, resets {p['resets_at']})")
    else:
        print("  today           : no daily trial limit reported (subscribed key?)")
    if p["monthly_quota"] is not None:
        print(f"  this month      : {p['used_month']:,} / {p['monthly_quota']:,} chars used "
              f"({p['remaining_month']:,} left, month started {p['month_start']})")
    else:
        print("  this month      : no monthly quota reported")


# ---------------------------------------------------------------- scoring

def _wait_seconds(resp, body):
    """Seconds to wait before retrying, or None if the docs say retrying cannot help.
    body.retry_after > Retry-After header > X-RateLimit-Reset (seconds, not a timestamp)."""
    for v in (body.get("retry_after") if isinstance(body, dict) else None,
              resp.headers.get("retry-after"),
              resp.headers.get("x-ratelimit-reset") if resp.status_code != 429 else None):
        try:
            if v is not None:
                return float(v)
        except ValueError:
            pass
    return None


def score(text, key, budget, retries=3):
    check_stop()          # every Sapling call is a safe point: the last round is already checkpointed
    need = int(len(text))
    avail = budget.available()
    if avail is not None and need > avail:
        raise StopRun(f"next scoring needs ~{need:,} chars but only {avail:,} are left "
                      f"(today / this month / --char-budget). Progress is checkpointed.")
    r = None
    for attempt in range(retries + 1):
        try:
            # zero_retention: Sapling caches results on identical text for 3 days and returns the
            # cached score (unbilled) on a repeat; with zero_retention every request is scored fresh
            # and billed, and the text isn't kept. Without it, stability re-scores and rechecks
            # would just repeat the first answer.
            r = httpx.post(DETECT_URL, json={"key": key, "text": text, "sent_scores": True,
                                             "zero_retention": True,
                                             "return_usage": True}, timeout=120)
        except httpx.TransportError as e:
            if attempt < retries:
                nap(5 * (attempt + 1))
                continue
            raise StopRun(f"network error talking to Sapling: {e}")
        if r.status_code == 200:
            break
        try:
            body = r.json()
        except ValueError:
            body = {}
        wait = _wait_seconds(r, body)
        msg = body.get("msg", r.text[:200]) if isinstance(body, dict) else r.text[:200]
        if r.status_code == 402:
            when = f"in {fmt_secs(wait)}" if wait else "at the next UTC midnight"
            raise StopRun(f"402: allowance used up ({msg}). Resets {when}. Progress is checkpointed.")
        if r.status_code == 429 and wait is None:
            raise StopRun(f"429 with no retry_after ({msg}): this text is larger than the key's "
                          f"whole allowance, so retrying can never succeed.")
        if r.status_code in (429, 503):
            wait = wait if wait is not None else 10
            code = body.get('code', '') if isinstance(body, dict) else ''
            if wait <= MAX_SLEEP and attempt < retries:
                what = "service unavailable" if r.status_code == 503 else "rate limited"
                print(f"  {r.status_code} ({what}): waiting {fmt_secs(wait)} then retrying...",
                      flush=True)
                nap(wait + 1)
                continue
            if r.status_code == 503:
                raise StopRun(f"503 {code}: Sapling service unavailable (outage or maintenance, "
                              f"not a quota limit; {msg}). Gave up after {attempt + 1} attempt(s). "
                              f"Progress is checkpointed; rerun once the service is back.")
            raise StopRun(f"429 {code}: allowance refills in {fmt_secs(wait)}. "
                          f"Stopping; rerun after that.")
        if r.status_code in (401, 403):
            raise StopRun(f"{r.status_code}: key rejected ({msg}).")
        r.raise_for_status()
    data = r.json()
    used = int((data.get("usage") or {}).get("characters", need))
    budget.charge(used)
    budget.observe_header(r.headers.get("x-ratelimit-remaining"))
    sents = [{"text": s.get("sentence", ""), "ai_prob": float(s.get("score", 0.0)),
              "start": s.get("start"), "end": s.get("end")}
             for s in (data.get("sentence_scores") or []) if s.get("sentence")]
    return {"ai_prob": float(data["score"]), "sentences": sents, "chars": used,
            "version": data.get("version")}


# ---------------------------------------------------------------- rewriting steps

def rewrite_sentences(text, sentences, k, diversity, seed):
    picks = sorted(sentences, key=lambda s: s["ai_prob"], reverse=True)[:k]
    # one batched rewrite for all picked sentences (each still rewritten independently)
    rewritten = dict(zip(map(id, picks), rewrite_many([s["text"] for s in picks], diversity)))
    out, done = text, []
    # apply from the end of the text so earlier offsets stay valid
    for s in sorted(picks, key=lambda s: s["start"] if s["start"] is not None else -1, reverse=True):
        new = rewritten[id(s)]
        st, en = s["start"], s["end"]
        if st is not None and en is not None and out[st:en] == s["text"]:
            out = out[:st] + new + out[en:]
        elif s["text"] in out:
            out = out.replace(s["text"], new, 1)
        else:
            continue
        done.append({"prob_before": round(s["ai_prob"], 4), "before": s["text"], "after": new})
    return out, done


# ---------------------------------------------------------------- facts
#
# What counts as a fact, and what counts as damage, for the bench.
#
# One definition, used twice:
#   - the fact lock (rewriter section) uses it to refuse any rewritten sentence that changes a fact
#   - the bench uses it to measure damage in the final output (numbers_changed, names_lost, junk)
#
# So the lock protects exactly what the bench measures.

NUM_RE = re.compile(r"\d[\d,.]*\d%?|\d%?")
WORD_RE = re.compile(r"[^\W\d_][\w'’-]*")
SENT_START = set('.!?:"“”(\'')


def _nfc(t):
    return unicodedata.normalize("NFC", t)


NUMBER_WORDS = {  # "one" is left out: too often a pronoun ("one of the")
    "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve",
    "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen", "twenty",
    "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety", "hundred", "thousand",
    "million", "billion", "dozen", "half", "twice", "double", "triple"}


def numbers(t):
    t = _nfc(t)
    found = Counter(NUM_RE.findall(t))
    # hyphenated words are checked part by part, so "twenty-five" counts as twenty + five
    found.update(p for w in WORD_RE.findall(t) for p in w.lower().split("-") if p in NUMBER_WORDS)
    return found


# ---- junk: text the rewriter inserted that isn't real prose
_DICT = None
JUNK_TOKEN_RE = re.compile(r"__[A-Z]+\d{4}__|(?i:paraphrase\s*:)|</?s>|<pad>")
SUFFIXES = ("'s", "’s", "ies", "ied", "ing", "es", "ed", "ly", "er", "est", "s", "d")


def _dict_words():
    global _DICT
    if _DICT is None:
        p = Path("/usr/share/dict/words")
        _DICT = {w.strip().lower() for w in p.read_text().splitlines()} if p.exists() else set()
    return _DICT


try:
    from wordfreq import zipf_frequency as _zipf   # modern word list; optional
except ImportError:
    _zipf = None
COMMON_ZIPF = 3.0   # "common English word" cutoff; rarer real words can still be flagged


def _known(w, vocab):
    lw = w.lower().strip("'’-")
    if not lw or lw in vocab or lw in _dict_words():
        return True
    if _zipf is not None and "-" not in lw and _zipf(lw, "en") >= COMMON_ZIPF:
        return True
    if "-" in lw:
        return all(_known(p, vocab) for p in lw.split("-") if p)
    for suf in SUFFIXES:
        if lw.endswith(suf) and len(lw) > len(suf) + 1:
            stem = lw[:-len(suf)]
            for cand in (stem, stem + "e", stem + "y", stem[:-1] if len(stem) > 2 and stem[-1] == stem[-2] else stem):
                if cand in vocab or cand in _dict_words():
                    return True
    return False


def _segments(t):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+", _nfc(t)) if s.strip()]


def _is_fragment(seg):
    words = WORD_RE.findall(seg)
    return len(words) <= 2 or seg[0].islower()


def junk(src, out):
    """Inserted junk, judged against the source: leftover masking/prompt tokens, non-words
    (not in the source and not in /usr/share/dict/words, allowing common suffixes), new
    sentence fragments (<=2 words or starting lowercase) and new duplicated sentences."""
    vocab = {w.lower() for w in WORD_RE.findall(_nfc(src))}
    tokens = JUNK_TOKEN_RE.findall(out)
    nonwords = sorted({w for w in WORD_RE.findall(_nfc(out)) if not _known(w, vocab)}) \
        if _dict_words() else []
    src_frag = Counter(s for s in _segments(src) if _is_fragment(s))
    out_frag = Counter(s for s in _segments(out) if _is_fragment(s))
    new_frags = sorted((out_frag - src_frag).elements())
    src_dup = Counter(_segments(src))
    out_dup = Counter(_segments(out))
    new_dups = sorted(s for s, n in out_dup.items() if n > 1 and n > src_dup.get(s, 0))
    return {"junk_fragments": len(tokens) + len(nonwords) + len(new_frags) + len(new_dups),
            "junk_tokens": tokens, "nonwords": nonwords,
            "new_fragments": new_frags, "new_duplicates": new_dups}


def proper_nouns(t):
    """Capitalized words that appear at least once mid-sentence (so 'The', 'When' don't count)."""
    t = _nfc(t)
    found = set()
    for m in WORD_RE.finditer(t):
        w = m.group()
        if not w[0].isupper() or w == "I":
            continue
        prev = t[:m.start()].rstrip()
        if prev and prev[-1] not in SENT_START:
            found.add(w)
    return found


def corruption(src, out):
    n_src, n_out = numbers(src), numbers(out)
    missing_nums = n_src - n_out
    added_nums = n_out - n_src
    out_words = set(WORD_RE.findall(_nfc(out)))
    lost = sorted(proper_nouns(src) - out_words)
    return {"numbers_changed": sum(missing_nums.values()),
            "numbers_missing": sorted(missing_nums.elements()),
            "numbers_added": sorted(added_nums.elements()),
            "names_lost": len(lost), "names_lost_list": lost,
            **junk(src, out)}


# ---------------------------------------------------------------- rewriter (fact-locked T5)
#
# Fact-locked T5 rewriter.
#
# The rewriter may change wording. It may not change facts. There is no unlocked mode:
# humanize_text / humanize_many refuse to run until set_facts(original) has been called.
#
# What is a fact (defined once, in the facts section, and also used by the bench's damage check):
#   - every number, including written-out number words (two, dozen, half, twice, ...)
#   - every proper noun of the ORIGINAL sample (capitalized words that appear mid-sentence)
#
# How the lock works, per sentence:
#   1. shield   texthumanizer's own protected terms (citations, DOIs, URLs, years, percentages,
#               units, abbreviations, figure/table references) are swapped for placeholder tokens
#               before T5 sees the sentence, and put back afterwards. Numbers and names are NOT
#               swapped for tokens: on test text, T5 garbled the tokens and copied real numbers and
#               names more reliably, so extra shielding cut the share of sentences rewritten from
#               83% to 43% with no gain in safety. Step 2 is what guarantees the facts.
#   2. check    the rewritten sentence is refused if it
#                 - has a different count of any number or number word than the sentence it replaces
#                 - is missing a protected name that the sentence had
#                 - adds a new name (a capitalized mid-sentence word the sentence didn't have)
#                 - has leftover placeholder or prompt tokens
#                 - has a non-word (not in the original sample, the system dictionary or the
#                   common-English list), or a new sentence fragment
#                 - is unchanged
#   3. retry    refused sentences are generated again, up to fact_retries more times (default 2)
#   4. keep     a sentence that is still refused keeps its original wording, unchanged
#
# Nothing in this file adds mistakes, typos or noise on purpose. The only step that changes
# words is the T5 paraphrase; every other step either protects or refuses.
#
# Kept from texthumanizer 1.1.3: the model (humarin/chatgpt_paraphraser_on_T5_base), the prompt
# "paraphrase: {sentence} </s>", its term masking (step 1), its sentence
# splitting, the rule that sentences under 4 words are left alone, its sampling (temperature
# 0.6+0.6d, top-k int(30+70d), top-p 0.85+0.10d), the per-sentence length cap
# min(256, max(20, 3 x words)) new tokens, and its cleanup. Sentences are joined with spaces,
# so whole-document rewrites drop line breaks, as texthumanizer does.
#
# Changed from texthumanizer: the text is split into sentences BEFORE masking (so a sentence
# that starts with a masked year or abbreviation is still its own sentence), the model is called as a seq2seq
# model on the Apple GPU (MPS) when available, sentences are batched into fewer generate()
# calls, and the fact lock above.
#
# Reproducibility: generation is sampled, so the exact text depends on (seed, device, batch
# size, fact_retries). For a fixed combination the output is repeatable; all are logged per run.

_TH = None


def _th():
    """texthumanizer's humanizer module (term masking, sentence splitting), imported on first
    use so --estimate/--summary/--table work without it."""
    global _TH
    if _TH is None:
        import texthumanizer.humanizer as th
        assert th.TextHumanizer.DEFAULT_MODEL == MODEL, "texthumanizer's default model changed"
        _TH = th
    return _TH


MODEL = "humarin/chatgpt_paraphraser_on_T5_base"   # texthumanizer 1.1.3 DEFAULT_MODEL

CONFIG = {"device": None, "seed": 0, "batch_size": 16, "fact_retries": 2, "rewriter": "t5"}
TIMING = {"load_s": 0.0, "generate_calls": 0, "generate_s": 0.0,
          "sentences_generated": 0, "sentences_skipped_short": 0}

# Fact-lock accounting (cumulative; the bench logs per-round deltas).
REJECT_REASONS = ("unchanged", "tokens", "numbers", "names_missing", "names_added",
                  "nonwords", "fragments")
FACT_LOCK = {"sentences_in": 0, "short_verbatim": 0, "accepted_first_try": 0,
             "accepted_after_retry": 0, "kept_original": 0, "regenerations": 0,
             **{f"rejected_{r}": 0 for r in REJECT_REASONS}}

_LOCK_FACTS = {"source_sha": None, "names": [], "vocab": set()}
_M = {}
_LOAD_LOCK = threading.Lock()

TOKEN_RE = re.compile(r"__[A-Z]+\d{4}__")


def configure(device="auto", seed=0, batch_size=16, fact_retries=2, rewriter="t5"):
    CONFIG.update(device=device, seed=seed, batch_size=max(1, int(batch_size)),
                  fact_retries=max(0, int(fact_retries)), rewriter=rewriter)


_SPECS = {}


def rewriter_spec():
    name = CONFIG["rewriter"]
    if name not in _SPECS:
        _SPECS[name] = resolve_rewriter(name)
    return _SPECS[name]


def rewriter_id():
    spec = rewriter_spec()
    if spec["kind"] == "t5":
        return REWRITER_ID
    return f"fact-locked {spec['label']} (texthumanizer 1.1.3 term masking and cleanup)"


def lock_config():
    """What the lock protects and refuses, for the run log."""
    return {"fact_retries": CONFIG["fact_retries"], "protected_names": len(_LOCK_FACTS["names"]),
            "checks": ["numbers incl. number words", "proper nouns of the original",
                       "no new names", "no leftover tokens", "no non-words", "no new fragments"],
            "shields": "texthumanizer terms (citations, DOIs, URLs, years, %, units, ABBR, fig refs)",
            "refuses": list(REJECT_REASONS),
            "on_refusal": "regenerate up to fact_retries times, then keep the original sentence"}


def set_facts(original):
    """Fix the facts to protect from the original sample (not the latest rewrite), so a
    name that later moves to the start of a sentence is still protected."""
    import hashlib
    _LOCK_FACTS.update(source_sha=hashlib.sha256(original.encode("utf-8")).hexdigest(),
                       names=sorted(proper_nouns(original)),
                       vocab={w.lower() for w in WORD_RE.findall(_nfc(original))})


def gpu_info():
    import torch
    return {"cuda": torch.cuda.is_available(),
            "mps": bool(torch.backends.mps.is_available()),
            "torch": torch.__version__}


def load():
    """Load tokenizer + model once per process (thread-safe, so it can be started in the
    background while the round-0 API call is in flight)."""
    with _LOAD_LOCK:
        return _load()


def _load():
    if _M:
        return _M
    t = time.monotonic()
    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer
    want = CONFIG["device"] or "auto"
    if want == "auto":
        want = "cuda" if torch.cuda.is_available() else (
            "mps" if torch.backends.mps.is_available() else "cpu")
    tok = AutoTokenizer.from_pretrained(MODEL)
    model = AutoModelForSeq2SeqLM.from_pretrained(MODEL).to(want).eval()
    torch.manual_seed(CONFIG["seed"])
    _M.update(tok=tok, model=model, device=want, torch=torch)
    TIMING["load_s"] += time.monotonic() - t
    return _M


# ---------------------------------------------------------------- step 1: shield

def _shield(sentence):
    """texthumanizer's own term masking. Returns (masked sentence, token -> original)."""
    return _th()._mask_terms(sentence)


# ---------------------------------------------------------------- step 2: check

def _words(t):
    return set(WORD_RE.findall(_nfc(t)))


def _fragments(t):
    return Counter(s for s in _segments(t) if _is_fragment(s))


def check(src, cand):
    """Reasons to refuse `cand` as a rewrite of `src` ([] = accepted)."""
    if cand.strip() == src.strip():
        return ["unchanged"]
    reasons = []
    if TOKEN_RE.search(cand) or JUNK_TOKEN_RE.search(cand) or ("__" in cand and "__" not in src):
        reasons.append("tokens")
    if numbers(cand) != numbers(src):
        reasons.append("numbers")
    src_w, cand_w = _words(src), _words(cand)
    if any(n in src_w and n not in cand_w for n in _LOCK_FACTS["names"]):
        reasons.append("names_missing")
    if proper_nouns(cand) - src_w:
        reasons.append("names_added")
    if _dict_words():
        vocab = _LOCK_FACTS["vocab"] | {w.lower() for w in src_w}
        if any(not _known(w, vocab) for w in cand_w):
            reasons.append("nonwords")
    if _fragments(cand) - _fragments(src):
        reasons.append("fragments")
    return reasons


# ---------------------------------------------------------------- T5 generation

def _sampling(diversity):
    d = max(0.0, min(1.0, diversity))
    return {"temperature": 0.6 + d * 0.6, "top_k": int(30 + d * 70), "top_p": 0.85 + d * 0.10}


def _cleanup(out, sentence):
    """texthumanizer's cleanup, verbatim in effect."""
    out = re.sub(r"(?i)paraphrase\s*:", "", out.strip())
    out = out.replace("</s>", "").replace("<pad>", "").replace("<s>", "")
    out = re.sub(r"\s+", " ", out).strip()
    if out:
        out = out[0].upper() + out[1:]
    if len(out) < 5 or out.lower() == sentence.lower():
        return sentence
    return out


def _generate(prompts_in, diversity, attempt=0):
    """One paraphrase per input from the chosen rewriter. Order is preserved."""
    kind = rewriter_spec()["kind"]
    if kind == "claude":
        return _claude_generate(prompts_in, attempt)
    if kind == "local":
        return _local_generate(prompts_in, diversity, attempt)
    return _t5_generate(prompts_in, diversity)


def _t5_generate(prompts_in, diversity):
    """One paraphrase per input, in batched generate() calls. Order is preserved."""
    m = load()
    tok, model, torch = m["tok"], m["model"], m["torch"]
    results = [None] * len(prompts_in)
    order = sorted(range(len(prompts_in)), key=lambda i: len(prompts_in[i]))  # less padding
    params = _sampling(diversity)
    bs = CONFIG["batch_size"]
    for k in range(0, len(order), bs):
        idx = order[k:k + bs]
        prompts = [f"paraphrase: {prompts_in[i]} </s>" for i in idx]
        caps = [min(256, max(20, len(prompts_in[i].split()) * 3)) for i in idx]
        enc = tok(prompts, return_tensors="pt", padding=True).to(m["device"])
        t = time.monotonic()
        with torch.inference_mode():
            out = model.generate(**enc, max_new_tokens=max(caps), do_sample=True,
                                 num_return_sequences=1, **params)
        if m["device"] == "mps":
            torch.mps.synchronize()
        TIMING["generate_s"] += time.monotonic() - t
        TIMING["generate_calls"] += 1
        TIMING["sentences_generated"] += len(idx)
        for i, seq, cap in zip(idx, out, caps):
            results[i] = tok.decode(seq[1:1 + cap], skip_special_tokens=True)
    return results


# ---------------------------------------------------------------- Claude generation
#
# --rewriter opus | sonnet | haiku. A drop-in for _t5_generate: the same masked sentences in, one
# paraphrase each out, and the same fact lock on every reply. Each request stands alone: the
# instructions below and the sentences, nothing else (no conversation, no files, no folder). The
# key is the bench's own, from .env; nothing set for other tools is used.

CLAUDE_BATCH = 40          # sentences per request
CLAUDE_EFFORT = "medium"
CLAUDE_MAX_TOKENS = 16000
CLAUDE_FALLBACK_BETA = "server-side-fallback-2026-07-01"
CLAUDE = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0, "refusals": 0,
          "bad_replies": 0, "fallback_replies": 0, "last_call_empty": False}
CLAUDE_COUNTS = ("requests", "input_tokens", "output_tokens", "refusals", "bad_replies", "fallback_replies")
_CLAUDE_CLIENT = {}
CLAUDE_SYSTEM = (
    "You paraphrase sentences for a research benchmark that measures how AI-text detectors respond "
    "to rewriting. Rewrite each sentence so it says exactly the same thing in different words. Keep "
    "every number, date, name, unit and fact exactly as written; add nothing and leave nothing out. "
    "Keep each placeholder such as __TERM0001__ exactly as it appears. Return one rewrite for every "
    "sentence, with its id.")
CLAUDE_RETRY_NOTE = (
    "An earlier rewrite of these sentences was refused because it changed a number or a name, added "
    "a name, dropped a placeholder or used a word that isn't real. Keep all of those exactly.")
CLAUDE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["rewrites"],
    "properties": {"rewrites": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["id", "text"],
        "properties": {"id": {"type": "integer"}, "text": {"type": "string"}}}}}}


def claude_key():
    load_env()
    return os.environ.get(CLAUDE_KEY_NAME) or None


def _claude_client():
    if not _CLAUDE_CLIENT:
        key = claude_key()
        if not key:
            raise StopRun("the Claude rewriter needs an Anthropic key: run ./setup.sh --key anthropic in Terminal")
        import anthropic
        # the bench's own key and Anthropic's own address: nothing inherited from the environment
        # (another tool's key, an `ant auth login` profile or a different address)
        for v in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_PROFILE",
                  "ANTHROPIC_CUSTOM_HEADERS"):
            os.environ.pop(v, None)
        _CLAUDE_CLIENT.update(client=anthropic.Anthropic(api_key=key, base_url=ANTHROPIC_URL,
                                                         max_retries=3, timeout=300.0), lib=anthropic)
    return _CLAUDE_CLIENT


def _claude_call(req, spec):
    c = _CLAUDE_CLIENT
    lib = c["lib"]
    try:
        if spec["fallbacks"]:   # a refused request is re-run on Anthropic's fallback model (logged)
            return c["client"].beta.messages.create(**req, betas=[CLAUDE_FALLBACK_BETA], fallbacks="default")
        return c["client"].messages.create(**req)
    except lib.AuthenticationError:
        raise StopRun("Anthropic refused the key. Replace it with ./setup.sh --key anthropic")
    except lib.PermissionDeniedError:
        raise StopRun(f"this Anthropic key can't use {spec['model']}")
    except lib.RateLimitError:
        raise StopRun("Anthropic's rate limit or spending limit is still in force after retries; try later")
    except lib.APIStatusError as e:   # (the message isn't printed: keep sample text off the screen)
        raise StopRun(f"Anthropic returned error {e.status_code} (request {e.request_id or 'unknown'})")
    except lib.APIConnectionError:
        raise StopRun("couldn't reach Anthropic (network); try again later")


def _claude_generate(prompts_in, attempt):
    spec = rewriter_spec()
    _claude_client()
    out = list(prompts_in)   # a sentence that doesn't come back stays as it was: the lock keeps it
    usable = 0
    for k in range(0, len(prompts_in), CLAUDE_BATCH):
        part = list(range(k, min(k + CLAUDE_BATCH, len(prompts_in))))
        user = json.dumps({"sentences": [{"id": i, "text": prompts_in[i]} for i in part]}, ensure_ascii=False)
        if attempt:
            user = CLAUDE_RETRY_NOTE + "\n\n" + user
        req = {"model": spec["model"], "max_tokens": CLAUDE_MAX_TOKENS, "system": CLAUDE_SYSTEM,
               "messages": [{"role": "user", "content": user}],
               "output_config": {"effort": CLAUDE_EFFORT,
                                 "format": {"type": "json_schema", "schema": CLAUDE_SCHEMA}}}
        t = time.monotonic()
        try:
            resp = _claude_call(req, spec)
        finally:
            TIMING["generate_s"] += time.monotonic() - t
        TIMING["generate_calls"] += 1
        TIMING["sentences_generated"] += len(part)
        u = resp.usage
        tin, tout = u.input_tokens or 0, u.output_tokens or 0
        CLAUDE.update(requests=CLAUDE["requests"] + 1, input_tokens=CLAUDE["input_tokens"] + tin,
                      output_tokens=CLAUDE["output_tokens"] + tout,
                      usd=CLAUDE["usd"] + (tin * spec["price"][0] + tout * spec["price"][1]) / 1e6)
        if resp.model != spec["model"]:
            CLAUDE["fallback_replies"] += 1
        if resp.stop_reason == "refusal":
            CLAUDE["refusals"] += 1
            continue
        texts = [b.text for b in resp.content if b.type == "text"]
        try:
            items = json.loads(texts[-1])["rewrites"]
        except (IndexError, TypeError, ValueError, KeyError):
            CLAUDE["bad_replies"] += 1   # cut off or not the asked-for shape: these stay as they were
            continue
        want = set(part)
        usable += 1
        for it in items if isinstance(items, list) else []:
            if isinstance(it, dict) and it.get("id") in want and isinstance(it.get("text"), str):
                out[it["id"]] = it["text"]
                want.discard(it["id"])
    CLAUDE["last_call_empty"] = not usable   # every request refused or unusable: asking again won't help
    return out


def check_claude():
    """Is the Anthropic key good, and which Claude rewriters can it use? Free: lists models only."""
    if not claude_key():
        sys.exit("No Anthropic key yet. Run ./setup.sh --key anthropic in Terminal (it's typed at a hidden prompt).")
    c = _claude_client()
    for name, spec in REWRITERS.items():
        if spec["kind"] != "claude":
            continue
        try:
            c["client"].models.retrieve(spec["model"])
            print(f"  --rewriter {name}: {spec['label']} is available to this key")
        except c["lib"].AuthenticationError:
            sys.exit("  Anthropic refused the key. Replace it with ./setup.sh --key anthropic")
        except c["lib"].NotFoundError:
            print(f"  --rewriter {name}: {spec['model']} is not available to this key")
        except c["lib"].APIConnectionError:
            sys.exit("  Couldn't reach Anthropic (network).")


# ---------------------------------------------------------------- a local or cloud model as the rewriter
#
# Any model behind the OpenAI chat format: a model app on this computer (Ollama, LM Studio,
# llama.cpp's server and others) or a cloud service (OpenAI, Google Gemini, OpenRouter and
# others). Same job as Claude's: the same instruction, the sentences as JSON, a JSON list of
# rewrites back, and the same fact lock on every reply. Small models follow the reply format less
# well, so requests are smaller, and a reply that can't be read is asked again one sentence at a
# time. Models differ in the settings they take, so a setting one refuses is left out from then on.

LOCAL_BATCH = 8            # sentences per request
LOCAL_MAX_TOKENS = 8192    # room for a model that thinks before it answers
LOCAL_TIMEOUT = 600.0      # seconds per request: a big model on a small computer is slow
LOCAL = {"requests": 0, "input_tokens": 0, "output_tokens": 0, "bad_replies": 0, "last_call_empty": False}
LOCAL_COUNTS = ("requests", "input_tokens", "output_tokens", "bad_replies")
_LOCAL = {"plain": False,  # True once the server has refused response_format: ask in words only
          "batch_fails": 0,  # unreadable batch replies in a row; at 2 the run goes one sentence at a time
          "tokens": None,    # the reply-length setting in use: max_tokens or max_completion_tokens
          "swapped": False,  # the reply-length setting has been swapped once already
          "declined": False,  # the last reply was a refusal: asking again sentence by sentence won't help
          "no": []}          # settings this model refused, left out from then on: temperature, seed
LOCAL_RETRY_STATUS = (429, 500, 502, 503, 504, 529)   # a cloud service that's busy is asked again
NOT_FOR_TEXT = re.compile(   # listed models that don't rewrite text: left out of what's offered
    r"embed|tts|whisper|audio|realtime|transcri|speech|image|imagen|dall-e|sora|veo|video|moderation|rerank|"
    r"guard|banana|lyria|robotics|computer-use|search|deep-research|babbage|davinci|-live|aqa|:batch$",
    re.I)
_MODEL_LISTS = {}   # a cloud service's list, kept five minutes: (server, address, key digest) -> (when, lists)
_LIST_DATED = {}    # server name -> whether its list came with dates (then it's shown newest first)
LOCAL_FORMAT_NOTE = (' Reply with JSON only, in this shape: {"rewrites": [{"id": 0, "text": "..."}]}')


def _auth(sv):
    k = server_key(sv)
    return {"Authorization": f"Bearer {k}"} if k else {}


def server_models(sv, timeout=1.0, fresh=False):
    """(state, the models to offer, every model it lists). state is "ok", "off" (not answering),
    "nokey" (a cloud service whose key isn't in .env), "badkey" or "error". Asks only for the
    list: no text is sent. A cloud service's list is newest first and kept for five minutes."""
    cloud = sv["cloud"]
    key = server_key(sv)
    if cloud and not key:
        return "nokey", [], []
    ck = (sv["name"], sv["url"], hashlib.sha256((key or "").encode()).hexdigest()[:16])
    if cloud and not fresh and ck in _MODEL_LISTS and time.monotonic() - _MODEL_LISTS[ck][0] < 300:
        return _MODEL_LISTS[ck][1]
    try:
        if sv.get("check"):   # the list is open to everyone there: ask the address that needs the key
            if httpx.get(sv["url"] + sv["check"], headers=_auth(sv), timeout=timeout).status_code in (401, 403):
                return "badkey", [], []
        r = httpx.get(sv["url"] + "/models", headers=_auth(sv), timeout=timeout)
    except httpx.HTTPError:
        return "off", [], []
    if key and r.status_code in (400, 401, 403):
        return "badkey", [], []
    try:
        data = r.json().get("data") if r.status_code == 200 else None
    except (ValueError, AttributeError):
        data = None
    if not isinstance(data, list):
        return ("error" if cloud else "ok"), [], []
    rows = []
    for m in data:
        if not isinstance(m, dict) or not isinstance(m.get("id"), str):
            continue
        i = m["id"][7:] if m["id"].startswith("models/") else m["id"]   # Gemini lists models/NAME
        if not MODEL_ID_RE.match(i):
            continue
        made = m.get("architecture").get("output_modalities") if isinstance(m.get("architecture"), dict) else None
        when = m.get("created") if isinstance(m.get("created"), (int, float)) else 0
        rows.append((i, when, made == ["text"] if isinstance(made, list) else True))
    every = [i for i, _, _ in rows]
    if not cloud:
        return "ok", sorted(i for i in every if "embed" not in i.lower()), every
    rows.sort(key=lambda x: (-x[1], x[0]))
    _LIST_DATED[sv["name"]] = any(when for _, when, _ in rows)
    out = ("ok", [i for i, _, text in rows if text and not NOT_FOR_TEXT.search(i)], every)
    _MODEL_LISTS[ck] = (time.monotonic(), out)
    return out


def rewriter_catalog(timeout=1.0):
    """Every rewriter there is to pick: the built-in ones, each local server with whether it's
    answering and the models it lists, and each cloud service with whether its key is set (its
    models are listed only when asked for: server_models). Sends no text."""
    servers, cloud = [], []
    for sv in local_servers().values():
        if sv["cloud"]:
            cloud.append({**{k: sv[k] for k in ("name", "label", "host", "custom")}, "key": bool(server_key(sv)),
                          "key_cmd": f"./setup.sh --key {sv['name']}", "keys_at": sv.get("keys_at") or ""})
            continue
        state, models, _ = server_models(sv, timeout)
        servers.append({**{k: sv[k] for k in ("name", "label", "url", "remote", "custom")},
                        "running": state != "off", "models": models})
    return {"builtin": [{"id": k, "label": v["label"], "kind": v["kind"]} for k, v in REWRITERS.items()],
            "servers": servers, "cloud": cloud}


def mode_rewriters():
    """--rewriters: what --rewriter can be right now. Free: it only asks local servers for their lists."""
    cat = rewriter_catalog()
    print("Rewriters (--rewriter NAME):")
    for b in cat["builtin"]:
        note = ""
        if b["kind"] == "claude" and not claude_key():
            note = "   needs an Anthropic key: ./setup.sh --key anthropic"
        print(f"  {b['id']:<34}{b['label']}{note}")
    for sv in cat["servers"]:
        where = "another computer" if sv["remote"] else "this computer"
        if not sv["running"]:
            print(f"  {sv['name'] + ':MODEL':<34}{sv['label']} isn't answering at {sv['url']} ({where})")
        elif not sv["models"]:
            print(f"  {sv['name'] + ':MODEL':<34}{sv['label']} is running at {sv['url']} but lists no models ({where})")
        for m in sv["models"]:
            print(f"  {sv['name'] + ':' + m:<34}{m} in {sv['label']} ({where})")
    for sv in cat["cloud"]:
        note = (f"key set: ./run.sh --models {sv['name']} lists its models" if sv["key"]
                else f"needs a key: {sv['key_cmd']}")
        print(f"  {sv['name'] + ':MODEL':<34}{sv['label']} (cloud)   {note}")
    print("A local model runs in a model app such as Ollama or LM Studio. Add another server on the page, "
          "or in rewriters.json.\nA cloud service is sent the sentences being rewritten and bills its own key.")


def _key_trouble(sv, state):
    """What to say when a server's model list didn't come back, or None when it did."""
    if state == "nokey":
        return (f"{sv['label']} needs a key. Run ./setup.sh --key {sv['name']} in Terminal (it's typed at a "
                f"hidden prompt and saved only in .env).")
    if state == "badkey":
        return f"{sv['label']} refused the key. Replace it with ./setup.sh --key {sv['name']}"
    if state == "off" and sv["cloud"]:
        return f"Couldn't reach {sv['label']} at {sv['host']} (network)."
    if state == "off":
        return f"{sv['label']} isn't answering at {sv['url']}. Start it (open the app, or its server), then run this again."
    return None


def mode_models(name):
    """--models SERVER: the models one server or service lists. Free: no text is sent."""
    sv = local_servers().get(name)
    if not sv:
        sys.exit(f"Unknown server {name!r}. Servers: {', '.join(local_servers())}.")
    state, models, every = server_models(sv, timeout=20.0, fresh=True)
    if _key_trouble(sv, state):
        sys.exit(_key_trouble(sv, state))
    if state != "ok":
        sys.exit(f"{sv['label']} answered, but not with a model list.")
    print(f"{sv['label']}: {len(models)} models to rewrite with (--rewriter {name}:MODEL)"
          + (", newest first" if _LIST_DATED.get(name) else "") + ":")
    for m in models:
        print(f"  {name}:{m}")
    if len(every) > len(models):
        print(f"{len(every) - len(models)} more that it lists aren't shown (images, audio, embeddings, batch "
              f"variants and the like). A model that isn't shown can still be named.")


def mode_check_key(name):
    """--check-key NAME: is the key for this service good? Free: lists models only."""
    if name in RESERVED_NAMES:
        return check_claude()
    sv = local_servers().get(name)
    if not sv or not sv.get("key"):
        sys.exit(f"No service called {name!r} takes a key here. Try anthropic, "
                 f"{', '.join(k for k, v in local_servers().items() if v.get('key'))}.")
    if not server_key(sv):
        sys.exit(f"No {sv['label']} key yet. Run ./setup.sh --key {name} in Terminal (it's typed at a hidden prompt).")
    state, models, _ = server_models(sv, timeout=20.0, fresh=True)
    if _key_trouble(sv, state):
        sys.exit("  " + _key_trouble(sv, state))
    if state != "ok":
        print(f"  {sv['label']} answered, but not with a model list, so the key wasn't checked.")
    else:
        print(f"  {sv['label']} accepted the key: {len(models)} models to rewrite with. "
              f"./run.sh --models {name} lists them.")


def mode_key_info(name):
    """For setup.sh: the .env name of a service's key, the service's name and where keys are made."""
    sv = local_servers().get(name)
    if not sv or not sv.get("key"):
        sys.exit(f"No service called {name!r} takes a key. The names are: anthropic, "
                 f"{', '.join(k for k, v in local_servers().items() if v.get('key'))}.")
    print(sv["key"], sv["label"], sv.get("keys_at") or sv["host"], sep="\n")


def check_local(spec):
    """Before a run: is the server answering, is its key good, and does it have the model? Exits
    with what to do."""
    sv = spec["server"]
    state, models, every = server_models(sv, timeout=20.0 if sv["cloud"] else 5.0, fresh=True)
    if _key_trouble(sv, state):
        sys.exit(_key_trouble(sv, state))
    if every and spec["model"] not in every:
        sys.exit(f"{sv['label']} doesn't list a model called {spec['model']}. "
                 + (f"./run.sh --models {sv['name']} shows what it has." if sv["cloud"]
                    else f"It has: {', '.join(models[:20])}{' ...' if len(models) > 20 else ''}"))


def local_details(spec):
    """What the server says about the model (Ollama: digest, size, quantization), for the run log."""
    sv = spec["server"]
    if sv["cloud"]:
        return {}
    root = sv["url"][:-3] if sv["url"].endswith("/v1") else sv["url"]
    try:
        r = httpx.get(root + "/api/tags", headers=_auth(sv), timeout=3.0)
        for m in r.json().get("models") or []:
            if isinstance(m, dict) and spec["model"] in (m.get("name"), m.get("model")):
                d = m.get("details") if isinstance(m.get("details"), dict) else {}
                return {"digest": str(m.get("digest") or "")[:16], **{
                    k: str(d[k])[:40] for k in ("family", "parameter_size", "quantization_level", "format") if d.get(k)}}
    except (httpx.HTTPError, ValueError, AttributeError):
        pass
    return {}


def _local_post(spec, body):
    sv = spec["server"]
    tries = 4 if sv["cloud"] else 1   # a cloud service that's busy or rate-limiting is asked again
    for n in range(tries):
        last = n + 1 == tries
        try:
            r = httpx.post(sv["url"] + "/chat/completions", json=body, headers=_auth(sv), timeout=LOCAL_TIMEOUT)
        except httpx.TimeoutException:
            raise StopRun(f"{sv['label']} took more than {int(LOCAL_TIMEOUT // 60)} minutes on one request"
                          + ("" if sv["cloud"] else "; the model may be too big for this computer"))
        except httpx.HTTPError:
            if sv["cloud"] and not last:
                nap(2 * 2 ** n)
                continue
            raise StopRun(f"couldn't reach {sv['label']} (network); try again later" if sv["cloud"]
                          else f"couldn't reach {sv['label']} at {sv['url']}; is it still running?")
        if r.status_code not in LOCAL_RETRY_STATUS or last:
            return r
        try:
            wait = float(r.headers.get("retry-after") or 0)
        except ValueError:
            wait = 0
        nap(min(60.0, wait) if wait > 0 else 2 * 2 ** n)


def _local_body(spec, user, diversity):
    if _LOCAL["tokens"] is None:
        _LOCAL["tokens"] = spec["server"].get("tokens") or "max_tokens"
    body = {"model": spec["model"], "stream": False, _LOCAL["tokens"]: LOCAL_MAX_TOKENS,
            "messages": [{"role": "system", "content": CLAUDE_SYSTEM + LOCAL_FORMAT_NOTE},
                         {"role": "user", "content": user}]}
    if "temperature" not in _LOCAL["no"]:
        body["temperature"] = round(0.3 + 0.7 * diversity, 2)
    if "seed" not in _LOCAL["no"]:
        body["seed"] = CONFIG["seed"] + LOCAL["requests"]   # a new seed each request, the same from run to run
    if not _LOCAL["plain"]:
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": "rewrites", "strict": True, "schema": CLAUDE_SCHEMA}}
    return body


def _local_adapt(r):
    """A 400 usually names a setting this model or server doesn't take. Leave that one out (or swap
    the reply-length setting for its other name) and say True; False when nothing is left to
    change. Only the setting's name is looked for in the error; the error is never printed."""
    try:
        err = r.json()
        param = err["error"].get("param") if isinstance(err, dict) and isinstance(err.get("error"), dict) else None
    except (ValueError, AttributeError):
        param = None
    said = (param if isinstance(param, str) else "").lower() + " " + r.text[:2000].lower()
    sent = [_LOCAL["tokens"]] + [k for k in ("temperature", "seed") if k not in _LOCAL["no"]]
    hit = next((k for k in sent if k in said), None)
    if hit in ("max_tokens", "max_completion_tokens"):
        if _LOCAL["swapped"]:
            return False
        _LOCAL.update(tokens="max_completion_tokens" if hit == "max_tokens" else "max_tokens", swapped=True)
        return True
    if hit:
        _LOCAL["no"].append(hit)
        return True
    if not _LOCAL["plain"]:   # nothing named, or the schema: ask for the JSON in words only
        _LOCAL["plain"] = True
        return True
    return False


def _local_ask(spec, items, diversity, attempt):
    """One request for these (id, sentence) pairs. {id: rewrite} for what came back usable."""
    sv = spec["server"]
    user = json.dumps({"sentences": [{"id": i, "text": t} for i, t in items]}, ensure_ascii=False)
    if attempt:
        user = CLAUDE_RETRY_NOTE + "\n\n" + user
    t = time.monotonic()
    try:
        r = _local_post(spec, _local_body(spec, user, diversity))
        while r.status_code == 400 and _local_adapt(r):   # a setting this model doesn't take: ask without it
            r = _local_post(spec, _local_body(spec, user, diversity))
    finally:
        TIMING["generate_s"] += time.monotonic() - t
    TIMING["generate_calls"] += 1
    TIMING["sentences_generated"] += len(items)
    LOCAL["requests"] += 1
    _LOCAL["declined"] = False
    if r.status_code in (401, 403) and sv.get("key"):
        raise StopRun(f"{sv['label']} refused the key. Replace it with ./setup.sh --key {sv['name']}")
    if r.status_code == 402:
        raise StopRun(f"{sv['label']} says the account has no credit left")
    if r.status_code == 429:
        raise StopRun(f"{sv['label']}'s rate limit or spending limit is still in force after retries; try later")
    if r.status_code == 404:
        raise StopRun(f"{sv['label']} doesn't have the model {spec['model']}, or can't use it for chat")
    if r.status_code != 200:   # (the body isn't printed: it could quote a sentence)
        raise StopRun(f"{sv['label']} returned error {r.status_code}")
    try:
        data = r.json()
        usage = data.get("usage") or {}
        LOCAL["input_tokens"] += int(usage.get("prompt_tokens") or 0)
        LOCAL["output_tokens"] += int(usage.get("completion_tokens") or 0)
        choice = data["choices"][0]
        _LOCAL["declined"] = bool(choice["message"].get("refusal")) or choice.get("finish_reason") == "content_filter"
        text = choice["message"].get("content") or ""
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return {}
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S)   # a thinking model's notes, if left in
    a, b = text.find("{"), text.rfind("}")
    try:
        got = json.loads(text[a:b + 1])["rewrites"] if a >= 0 and b > a else None
    except (ValueError, KeyError, TypeError):
        got = None
    want = {i for i, _ in items}
    out = {}
    for it in got if isinstance(got, list) else []:
        if not isinstance(it, dict) or not isinstance(it.get("text"), str):
            continue
        try:
            i = int(it.get("id"))
        except (TypeError, ValueError):
            continue
        if i in want and it["text"].strip():
            out[i] = it["text"].strip()
    return out


def _local_generate(prompts_in, diversity, attempt):
    spec = rewriter_spec()
    out = list(prompts_in)   # a sentence that doesn't come back stays as it was: the lock keeps it
    usable = 0
    step = 1 if _LOCAL["batch_fails"] >= 2 else LOCAL_BATCH   # a model that can't do batches isn't asked for them
    for k in range(0, len(prompts_in), step):
        part = [(i, prompts_in[i]) for i in range(k, min(k + step, len(prompts_in)))]
        got = _local_ask(spec, part, diversity, attempt)
        if len(part) > 1 and not (not got and _LOCAL["declined"]):   # (a refusal says nothing about batches)
            _LOCAL["batch_fails"] = 0 if got else _LOCAL["batch_fails"] + 1
        if not got and len(part) > 1 and not _LOCAL["declined"]:   # couldn't read the reply: ask again, one sentence at a time
            LOCAL["bad_replies"] += 1
            for one in part:
                check_stop()
                g = _local_ask(spec, [one], diversity, attempt)
                if not g:
                    LOCAL["bad_replies"] += 1
                got.update(g)
        elif not got:
            LOCAL["bad_replies"] += 1
        usable += bool(got)
        for i, text in got.items():
            out[i] = text
        check_stop()
    LOCAL["last_call_empty"] = not usable
    return out


# ---------------------------------------------------------------- judges
#
# Free detectors on this computer (judges.py). They score; they never steer. A judge that can't load
# or score is left out with a note: the run goes on with Sapling.

_JUDGES = {"loaded": None, "notes": []}
_JUDGES_LOCK = threading.Lock()


def get_judges():
    with _JUDGES_LOCK:   # loaded once, possibly in the background while round 0 is being scored
        if _JUDGES["loaded"] is None:
            _JUDGES["loaded"] = judges.load(device="cpu", report=_JUDGES["notes"].append)
        return _JUDGES["loaded"]


def judge_scores(text):
    """({judge id: score 0-1, higher = more AI-like}, {judge id: raw margin}, seconds). Local only."""
    found = get_judges()
    while _JUDGES["notes"]:
        print(_JUDGES["notes"].pop(0))
    t = time.monotonic()
    scores, margins = {}, {}
    for j in found:
        try:
            r = j.score(text)
        except Exception as e:   # a judge is a view: never stop a run over one
            print(f"  judge {j.label}: couldn't score this text ({type(e).__name__}); left out")
            continue
        if r["score"] is not None:
            scores[j.id], margins[j.id] = round(r["score"], 4), round(r["margin"], 3)
    return scores, margins, round(time.monotonic() - t, 2)


def judges_line(scores):
    labels = {s["id"]: s["label"] for s in judges.SPECS}
    return ", ".join(f"{labels.get(k, k)} {v:.3f}" for k, v in scores.items())


# ---------------------------------------------------------------- steps 3-4: retry, keep

def _locked_paraphrase(sentences, diversity):
    results = list(sentences)
    shielded = {}
    for i, s in enumerate(sentences):
        masked, mapping = _shield(s)
        if len(masked.split()) >= 4:
            shielded[i] = (masked, mapping)
    short = len(sentences) - len(shielded)
    FACT_LOCK["sentences_in"] += len(sentences)
    FACT_LOCK["short_verbatim"] += short
    TIMING["sentences_skipped_short"] += short
    pending = list(shielded)
    for attempt in range(CONFIG["fact_retries"] + 1):
        if not pending:
            break
        if attempt:
            FACT_LOCK["regenerations"] += len(pending)
        raw = _generate([shielded[i][0] for i in pending], diversity, attempt)
        kind = rewriter_spec()["kind"]
        if (kind == "claude" and CLAUDE["last_call_empty"]) or (kind == "local" and LOCAL["last_call_empty"]):
            break   # refused, or nothing usable came back: keep the originals, don't ask again
        still = []
        for i, out in zip(pending, raw):
            masked, mapping = shielded[i]
            cand = _th()._restore_terms(_cleanup(out, masked), mapping)
            reasons = check(sentences[i], cand)
            if reasons:
                for r in reasons:
                    FACT_LOCK[f"rejected_{r}"] += 1
                still.append(i)
            else:
                results[i] = cand
                FACT_LOCK["accepted_after_retry" if attempt else "accepted_first_try"] += 1
        pending = still
    FACT_LOCK["kept_original"] += len(pending)
    return results


def humanize_many(texts, diversity):
    """Rewrite several texts (each split into sentences) in one batched, fact-locked pass."""
    if _LOCK_FACTS["source_sha"] is None:
        raise RuntimeError("fact lock not set: call set_facts(original_sample) first")
    flat, spans = [], []
    for t in texts:
        sents = [s for chunk in _th()._chunk_text(t.strip(), chunk_size=3) for s in chunk]
        spans.append((len(flat), len(sents)))
        flat.extend(sents)
    out = _locked_paraphrase(flat, diversity) if flat else []
    return [" ".join(out[start:start + n]) for start, n in spans]


def humanize_text(text, diversity):
    return humanize_many([text], diversity)[0]


def rewrite(text, diversity, seed=0):
    """Whole-text rewrite through the fact lock (seed is set once, in configure())."""
    return humanize_text(text, diversity)


def rewrite_many(texts, diversity):
    """Several independent rewrites in one batched pass (used for sentence rounds)."""
    return humanize_many(texts, diversity)


# ---------------------------------------------------------------- rewrite measures

def word_change_share(before, after):
    """Share of words changed by a rewrite: 1 - difflib similarity of the word sequences."""
    import difflib
    a, b = before.split(), after.split()
    if a == b:
        return 0.0
    return round(1 - difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), 4)


# ---------------------------------------------------------------- corpus / provenance

def load_corpus(only=None):
    prov = json.loads(PROVENANCE.read_text()) if PROVENANCE.exists() else {}
    samples = []
    for f in sorted(CORPUS.glob("*.txt")):
        name = f.stem
        if only and name not in only:
            continue
        text = f.read_text(encoding="utf-8")
        entry = prov.get(name)
        if entry is None:
            status = "MISSING"
        else:
            gaps = []
            for k in ("model", "prompt"):
                v = (entry.get(k) or "").strip()
                if not v:
                    gaps.append(f"{k} missing")
                elif v.lower() == "not kept":      # recorded gap, never a guess
                    gaps.append(f"{k} not kept")
            sha = hashlib.sha256(f.read_bytes()).hexdigest()
            if entry.get("sha256") and entry["sha256"] != sha:
                gaps.append("sha256 mismatch")
            status = "yes" if not gaps else "partial: " + ", ".join(gaps)
        samples.append({"name": name, "path": f, "text": text, "provenance": status})
    if only:
        missing = set(only) - {s["name"] for s in samples}
        if missing:
            sys.exit(f"--only: no corpus file for {', '.join(sorted(missing))}")
    return samples


# ---------------------------------------------------------------- results files (append-only)

def _append_row(path, columns, row):
    with whole_write():
        _append_row_now(path, columns, row)


def _append_row_now(path, columns, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists() or path.stat().st_size == 0
    if not new:
        with path.open(newline="") as f:
            header = next(csv.reader(f), [])
        if header != columns and header == columns[:len(header)]:
            _migrate(path, columns)
            header = columns
        if header != columns:
            raise SystemExit(f"{path} has a different header than this bench writes:\n  {header}\n"
                             f"Refusing to append. Move it aside (it is not touched).")
    with path.open("a", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        if new:
            w.writeheader()
        w.writerow({c: row.get(c, "") for c in columns})


def _migrate(path, columns):
    """New columns were appended to the schema: copy the file aside, then rewrite it with the
    new header. Existing cells are unchanged; the new columns start blank."""
    backup = path.with_name(f"{path.name}.bak-{datetime.now().strftime('%Y%m%dT%H%M%S')}")
    backup.write_bytes(path.read_bytes())
    rows = read_rows(path)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in columns})
    print(f"  migrated {path.name} to {len(columns)} columns (backup: {backup.name})")


def set_note(match, text):
    """Write the notes cell of the row whose output_file contains `match`. Only that cell changes."""
    rows = read_rows(CSV_PATH)
    hits = [r for r in rows if match in r.get("output_file", "")]
    if len(hits) != 1:
        sys.exit(f"--note: {len(hits)} rows match {match!r}; give a run id that matches exactly one.")
    with CSV_PATH.open(newline="") as f:
        header = next(csv.reader(f), [])
    if header != CSV_COLUMNS:
        _migrate(CSV_PATH, CSV_COLUMNS)
        rows = read_rows(CSV_PATH)
        hits = [r for r in rows if match in r.get("output_file", "")]
    hits[0]["notes"] = text
    tmp = CSV_PATH.with_suffix(".tmp")
    with whole_write():
        with tmp.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=CSV_COLUMNS)
            w.writeheader()
            for r in rows:
                w.writerow({c: r.get(c, "") for c in CSV_COLUMNS})
        os.replace(tmp, CSV_PATH)
    print(f"note set on {hits[0]['output_file']}: {text}")


def read_rows(path):
    if not path.exists():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def done_samples():
    return {r["sample"] for r in read_rows(CSV_PATH)}


# ---------------------------------------------------------------- one sample

SETTING_KEYS = ("top_k", "threshold", "stability_repeats", "fact_retries", "rewriter", "judges")


def saved_settings(name):
    """The settings a stopped run of `name` started with ({} if none was saved, or no checkpoint).
    A resumed run keeps them, so the pass rule never changes partway through a run."""
    path = STATE_DIR / f"{name}.json"
    try:
        saved = json.loads(path.read_text()).get("settings") or {}
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in saved.items() if k in SETTING_KEYS}   # (older runs also saved max_rounds)


def run_sample(s, args, key, budget):
    """One sample, resumable. Returns its log path, or None if a leftover checkpoint turned out to
    belong to a run that was already recorded."""
    name = s["name"]
    state_path = STATE_DIR / f"{name}.json"
    st = json.loads(state_path.read_text()) if state_path.exists() else None
    if st and any(r.get("output_file") == f"outputs/{name}__{st['run_id']}.txt" for r in read_rows(CSV_PATH)):
        # stopped between writing its results row and clearing its checkpoint: don't record it twice
        state_path.unlink(missing_ok=True)
        print("  this run was already recorded; cleared its leftover checkpoint")
        if not args.rerun:
            event("skip", sample=name, reason="already recorded")
            return None
        st = None
    if st:
        print(f"  resuming from checkpoint (round {st['rounds']}, phase {st['phase']})")
        run_id = st["run_id"]
        saved = {k: v for k, v in (st.get("settings") or {}).items() if k in SETTING_KEYS}
        saved.setdefault("rewriter", "t5")   # a run started before the rewriter choice existed used T5
        if any(getattr(args, k) != v for k, v in saved.items()):
            named = args.rewriter
            args = argparse.Namespace(**{**vars(args), **saved})
            print("  keeping the settings it started with: "
                  + ", ".join(f"{k.replace('_', ' ')} {v}" for k, v in saved.items()))
            try:
                kept = resolve_rewriter(args.rewriter) if args.rewriter != named else None
            except ValueError:
                kept = None
            if kept and kept["cloud"]:   # say so plainly: this command named a different rewriter
                print(f"  so its rewriter is still {kept['label']}: the sentences being rewritten are sent there")
    else:
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        st = {"run_id": run_id, "phase": "start", "rounds": 0, "text": s["text"],
              "last": None, "prob_start": None, "chars": 0, "seconds": 0.0,
              "sent_mode": "sentence", "version": None, "stability": [],
              "settings": {k: getattr(args, k) for k in SETTING_KEYS}}
    CONFIG["fact_retries"] = args.fact_retries   # per sample: a resumed run's own value mustn't carry over
    CONFIG["rewriter"] = args.rewriter
    kind = rewriter_spec()["kind"]
    cloud, local = kind == "claude", kind == "local"   # Claude; a model behind the chat format (local or cloud)
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOG_DIR / f"{name}__{run_id}.jsonl"

    def log(step):
        step["ts"] = now_iso()
        line = json.dumps(step, ensure_ascii=False) + "\n"
        with whole_write(), log_path.open("a") as f:
            f.write(line)

    def checkpoint():
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        data = json.dumps(st, ensure_ascii=False)
        tmp = state_path.with_suffix(".tmp")
        with whole_write():         # written aside, then swapped in: a checkpoint is never half a file
            tmp.write_text(data)
            os.replace(tmp, state_path)

    def timed(fn, *a):
        t = time.monotonic()
        try:
            return fn(*a)
        finally:
            st["seconds"] += time.monotonic() - t

    th = args.threshold
    set_facts(s["text"])          # facts come from the original sample, never a rewrite
    st.setdefault("noop_rounds", 0)
    st.setdefault("noop_streak", 0)
    st.setdefault("attempts", st["rounds"])
    st.setdefault("notes", [])
    st.setdefault("best", None)   # the lowest-scoring version so far: round, rounds since, text, score
    if st["phase"] == "start":
        gi = gpu_info()
        log({"round": "config", "rewriter": rewriter_id(), "rewriter_name": CONFIG["rewriter"],
             "model": rewriter_spec()["model"] or MODEL,
             **({"claude": {"effort": CLAUDE_EFFORT, "batch": CLAUDE_BATCH, "endpoint": ANTHROPIC_URL,
                            "fallbacks": "default" if rewriter_spec()["fallbacks"] else "none",
                            "price_per_mtok": list(rewriter_spec()["price"])}} if cloud else {}),
             **({"local": {"server": rewriter_spec()["server"]["name"], "app": rewriter_spec()["server"]["label"],
                           "url": rewriter_spec()["server"]["url"], "remote": rewriter_spec()["server"]["remote"],
                           "cloud": rewriter_spec()["server"]["cloud"], "key": rewriter_spec()["server"]["key"],
                           "batch": LOCAL_BATCH, "temperature": "0.3 + 0.7 x diversity",
                           "seed": "--seed + request number", "max_tokens": LOCAL_MAX_TOKENS,
                           "model_details": local_details(rewriter_spec())}} if local else {}),
             "judges": judges.describe() if args.judges else [],
             "device_requested": CONFIG["device"], "batch_size": CONFIG["batch_size"],
             "seed": CONFIG["seed"], "gpu_cuda": gi["cuda"], "gpu_mps": gi["mps"],
             "torch": gi["torch"], "round_ceiling": ROUND_CEILING, "stall_rounds": STALL_ROUNDS, "top_k": args.top_k,
             "threshold": th, "stability_repeats": args.stability_repeats,
             "fact_lock": lock_config(),
             "corpus_sha256": hashlib.sha256(s["text"].encode("utf-8")).hexdigest()})
    def warm():   # load T5 and the judges in the background while the round-0 API call is in flight
        if kind == "t5":
            load()
        if args.judges:
            get_judges()
    threading.Thread(target=warm, daemon=True).start()

    def judged(text):
        if not args.judges:
            return {}, {}
        js, jm, secs = judge_scores(text)
        if js:
            print(f"           judges: {judges_line(js)}  (local, {secs}s)")
        return js, {"judges": js, "judges_margin": jm, "judges_s": secs} if js else {}

    def claude_delta(before):   # what this round's rewriting used: Claude's bill, or a local model's counts
        if local:
            d = {k: LOCAL[k] - before["local_" + k] for k in LOCAL_COUNTS}
            st["local"] = {k: (st.get("local") or {}).get(k, 0) + d[k] for k in LOCAL_COUNTS}
            return {"local": d}
        if not cloud:
            return {}
        d = {k: CLAUDE[k] - before[k] for k in CLAUDE_COUNTS}
        d["usd"] = round(CLAUDE["usd"] - before["usd"], 6)
        st["claude"] = {k: (st.get("claude") or {}).get(k, 0) + d[k] for k in (*CLAUDE_COUNTS, "usd")}
        return {"claude": d}

    def phase_snapshot():
        return {**TIMING, **{f"lock_{k}": v for k, v in FACT_LOCK.items()}}

    def lock_delta(before):
        return {k: v - before[f"lock_{k}"] for k, v in FACT_LOCK.items()}

    def phase_delta(before):
        after = TIMING
        return {"model_load_s": round(after["load_s"] - before["load_s"], 2),
                "generate_calls": after["generate_calls"] - before["generate_calls"],
                "generate_s": round(after["generate_s"] - before["generate_s"], 2)}

    def timed_score(text):
        t = time.monotonic()
        res = timed(score, text, key, budget)
        return res, round(time.monotonic() - t, 2)

    if st["phase"] == "start":
        res, api_s = timed_score(st["text"])
        st.update(last=res, prob_start=res["ai_prob"], chars=st["chars"] + res["chars"],
                  version=res["version"], phase="loop")
        if not res["sentences"]:
            st["sent_mode"] = "doc_only"
            print("  sentence scores unavailable -> whole-document rewrites only (logged)")
        print(f"  round 0: ai_prob={res['ai_prob']:.4f}  (api {api_s}s)")
        js, jlog = judged(st["text"])
        st["judges_start"] = js
        log({"round": 0, "attempt": 0, "action": "score original",
             "ai_prob": round(res["ai_prob"], 4), "classification": "human" if res["ai_prob"] < th else "ai",
             "chars": res["chars"], "cum_chars": st["chars"], "api_s": api_s,
             "sentence_scores": len(res["sentences"]), "detector_version": res["version"], **jlog})
        event("score", sample=name, round=0, ai_prob=round(res["ai_prob"], 4), cum_chars=st["chars"],
              judges=js)
        st["best"] = {"round": 0, "since": 0, "text": st["text"], "res": res, "judges": js}
        checkpoint()
    if st["best"] is None and st["last"]:   # a run stopped before this rule existed
        st["best"] = {"round": st["rounds"], "since": 0, "text": st["text"], "res": st["last"]}

    while (st["phase"] == "loop" and st["last"]["ai_prob"] >= th and st["rounds"] < ROUND_CEILING
           and st["best"]["since"] < STALL_ROUNDS):
        check_stop()
        rnd = st["rounds"] + 1
        st["attempts"] += 1
        sents = st["last"]["sentences"]
        event("rewriting", sample=name, round=rnd, attempt=st["attempts"])
        before = phase_snapshot()
        claude_before = {**CLAUDE, **{"local_" + k: v for k, v in LOCAL.items()}}
        t_rw = time.monotonic()
        if rnd == 1 or not sents:
            if rnd > 1:
                st["sent_mode"] = "doc_only"
            action, changed = "whole-doc rewrite", []
            new_text = timed(rewrite, st["text"], 0.7, args.seed)
        else:
            action = f"sentence rewrite (top {args.top_k})"
            new_text, changed = timed(rewrite_sentences, st["text"], sents, args.top_k, 0.9, args.seed)
            if not changed:
                action = "whole-doc rewrite (no sentence could be located)"
                new_text = timed(rewrite, st["text"], 0.7, args.seed)
        timing = {**phase_delta(before), "rewrite_s": round(time.monotonic() - t_rw, 2)}
        lock = lock_delta(before)
        spent = claude_delta(claude_before)
        lock_msg = (f"fact lock: {lock['accepted_first_try'] + lock['accepted_after_retry']} rewritten, "
                    f"{lock['kept_original']} kept original")
        share = word_change_share(st["text"], new_text)
        if new_text.split() == st["text"].split():
            # no word moved (a whole-document rewrite that kept every sentence still drops line
            # breaks): flagged, not counted as a round, not re-scored, and the text stays as it was
            st["noop_rounds"] += 1
            st["noop_streak"] += 1
            log({"round": None, "attempt": st["attempts"], "action": action, "rewriter_noop": True,
                 "word_change_share": 0.0, "ai_prob": round(st["last"]["ai_prob"], 4),
                 "classification": "human" if st["last"]["ai_prob"] < th else "ai",
                 "chars": 0, "cum_chars": st["chars"], "api_s": 0.0, **timing,
                 "fact_lock": lock, "rewritten_sentences": changed, **spent})
            print(f"  attempt {st['attempts']}: {action} -> REWRITER NO-OP (text unchanged; not counted; "
                  f"{lock_msg})")
            event("noop", sample=name, attempt=st["attempts"], streak=st["noop_streak"])
            checkpoint()
            if st["noop_streak"] >= 3:
                st["notes"].append("stopped: rewriter no-op on 3 consecutive attempts")
                print("  rewriter produced no change 3 times in a row; stopping this sample")
                break
            continue
        st["noop_streak"] = 0
        print(f"  round {rnd}: {action} ({share:.1%} of words changed, {lock_msg}, "
              f"rewrite {timing['rewrite_s']}s) ...",
              flush=True)
        res, api_s = timed_score(new_text)   # may raise StopRun: the rewrite is redone on resume
        st.update(text=new_text, last=res, rounds=rnd, chars=st["chars"] + res["chars"],
                  version=res["version"] or st["version"])
        print(f"           ai_prob={res['ai_prob']:.4f}  (api {api_s}s)")
        js, jlog = judged(new_text)
        if res["ai_prob"] < st["best"]["res"]["ai_prob"]:
            st["best"] = {"round": rnd, "since": 0, "text": new_text, "res": res, "judges": js}
        else:
            st["best"]["since"] += 1
        c = corruption(s["text"], new_text)
        log({"round": rnd, "attempt": st["attempts"], "action": action, "rewriter_noop": False,
             "word_change_share": share, "ai_prob": round(res["ai_prob"], 4),
             "classification": "human" if res["ai_prob"] < th else "ai",
             "chars": res["chars"], "cum_chars": st["chars"], "api_s": api_s, **timing,
             "fact_lock": lock, "rewritten_sentences": changed, "numbers_changed": c["numbers_changed"],
             "names_lost": c["names_lost"], "junk_fragments": c["junk_fragments"], **jlog, **spent})
        print(f"           numbers_changed={c['numbers_changed']}  names_lost={c['names_lost']}  "
              f"junk={c['junk_fragments']}")
        event("score", sample=name, round=rnd, ai_prob=round(res["ai_prob"], 4), cum_chars=st["chars"],
              judges=js, usd=round((st.get("claude") or {}).get("usd", 0), 4) if cloud else None,
              rewritten=lock["accepted_first_try"] + lock["accepted_after_retry"],
              kept=lock["kept_original"], changed_share=share, numbers_changed=c["numbers_changed"],
              names_lost=c["names_lost"], junk=c["junk_fragments"])
        checkpoint()

    if st["phase"] == "loop":
        b = st["best"]
        if st["last"]["ai_prob"] < th:
            st["stop"] = "line"
        else:
            if st["noop_streak"] >= 3:
                st["stop"] = "noop"
            elif b["since"] >= STALL_ROUNDS:
                st["stop"] = "stalled"
                st["notes"].append(f"stopped: {STALL_ROUNDS} rounds in a row without a new lowest score")
                print(f"  {STALL_ROUNDS} rounds in a row without a new lowest score; stopping this sample")
            else:
                st["stop"] = "ceiling"
                st["notes"].append(f"stopped: reached the {ROUND_CEILING}-round ceiling")
                print(f"  reached the {ROUND_CEILING}-round ceiling; stopping this sample")
            if b["round"] != st["rounds"]:
                which = "the original" if b["round"] == 0 else f"round {b['round']}"
                st["notes"].append(f"final text is {which}, the lowest score ({b['res']['ai_prob']:.4f})")
                print(f"  keeping the lowest-scoring version: {which} (ai_prob={b['res']['ai_prob']:.4f})")
            st["text"], st["last"] = b["text"], b["res"]
        st["phase"] = "stability"
        checkpoint()

    detector_pass = st["last"]["ai_prob"] < th
    if st["phase"] == "stability" and detector_pass:
        while len(st["stability"]) < args.stability_repeats:
            res, api_s = timed_score(st["text"])
            st["stability"].append(round(res["ai_prob"], 4))
            st["chars"] += res["chars"]
            log({"round": "stability", "action": f"re-score #{len(st['stability'])}",
                 "ai_prob": round(res["ai_prob"], 4),
                 "classification": "human" if res["ai_prob"] < th else "ai",
                 "chars": res["chars"], "cum_chars": st["chars"], "api_s": api_s})
            print(f"  stability re-score {len(st['stability'])}: ai_prob={res['ai_prob']:.4f}")
            event("score", sample=name, round="stability", n=len(st["stability"]),
                  ai_prob=round(res["ai_prob"], 4), cum_chars=st["chars"])
            checkpoint()

    # ---- record
    c = corruption(s["text"], st["text"])
    clean = c["numbers_changed"] == 0 and c["names_lost"] == 0 and c["junk_fragments"] == 0
    stable = (all(p < th for p in st["stability"]) if st["stability"] else "") if detector_pass else ""
    with whole_write():   # output, row, stability rows, final log line, checkpoint cleared
        out_name = f"{name}__{st['run_id']}.txt"
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        (OUT_DIR / out_name).write_text(st["text"], encoding="utf-8")
        ts = now_iso()
        row = {
            "sample": name, "passed": "yes" if detector_pass and clean else "no",
            "rounds_used": st["rounds"], "prob_start": round(st["prob_start"], 4),
            "prob_final": round(st["last"]["ai_prob"], 4),
            "numbers_changed": c["numbers_changed"], "names_lost": c["names_lost"],
            "chars_used": st["chars"], "timestamp": ts,
            "detector_pass": "yes" if detector_pass else "no",
            "seconds_active": round(st["seconds"], 1), "sent_mode": st["sent_mode"],
            "stability_probs": " ".join(map(str, st["stability"])),
            "stable_now": {True: "yes", False: "no", "": ""}[stable],
            "detector_version": st["version"] or "", "provenance_complete": s["provenance"],
            "human_review": "", "output_file": f"outputs/{out_name}",
            "junk_fragments": c["junk_fragments"], "noop_rounds": st["noop_rounds"],
            "notes": "; ".join(st["notes"]),
            "rewriter": CONFIG["rewriter"],
            "rewriter_usd": round((st.get("claude") or {}).get("usd", 0), 4) if cloud else "",
            **{f"{j['id']}_start": (st.get("judges_start") or {}).get(j["id"], "") for j in judges.SPECS},
            **{f"{j['id']}_final": ((st.get("best") or {}).get("judges") or {}).get(j["id"], "")
               for j in judges.SPECS},
        }
        _append_row(CSV_PATH, CSV_COLUMNS, row)
        for p in st["stability"]:
            _append_row(STAB_PATH, STAB_COLUMNS, {
                "sample": name, "output_file": row["output_file"], "check_time": ts,
                "hours_since_pass": 0, "ai_prob": p, "verdict": "human" if p < th else "ai",
                "detector_version": st["version"] or "", "chars_used": len(st["text"])})
        log({"round": "final", "passed": row["passed"], "detector_pass": row["detector_pass"],
             "device": _M.get("device") if _M else None, "timing_totals": dict(TIMING),
             "fact_lock_totals": dict(FACT_LOCK),
             "seconds_active": row["seconds_active"],
             "judges_start": st.get("judges_start") or {}, "judges_final": (st.get("best") or {}).get("judges") or {},
             **({"claude_totals": st.get("claude") or {}} if cloud else {}),
             **({"local_totals": st.get("local") or {},   # settings: as this run of the command ended
                 "local_settings": {"schema": not _LOCAL["plain"], "left_out": sorted(_LOCAL["no"]),
                                    "length_setting": _LOCAL["tokens"]}} if local else {}),
             **{k: c[k] for k in ("numbers_missing", "numbers_added", "names_lost_list", "junk_tokens",
                                  "nonwords", "new_fragments", "new_duplicates")}})
        state_path.unlink(missing_ok=True)
    print(f"  -> passed={row['passed']} (detector {row['detector_pass']}), rounds={st['rounds']}, "
          f"{st['prob_start']:.4f} -> {st['last']['ai_prob']:.4f}, chars={st['chars']:,}, "
          f"stable_now={row['stable_now'] or 'n/a'}, noop attempts={st['noop_rounds']}")
    j0, j1 = st.get("judges_start") or {}, (st.get("best") or {}).get("judges") or {}
    if j0 or j1:
        labels = {j["id"]: j["label"] for j in judges.SPECS}
        print("     judges (score only, never steer): " + ", ".join(
            f"{labels[k]} {j0.get(k, float('nan')):.3f} -> {j1.get(k, float('nan')):.3f}"
            for k in labels if k in j0 or k in j1))
    if cloud:
        cs = st.get("claude") or {}
        print(f"     {rewriter_spec()['label']}: {cs.get('requests', 0)} requests, "
              f"{cs.get('input_tokens', 0):,} tokens in, {cs.get('output_tokens', 0):,} out, "
              f"about ${cs.get('usd', 0):.4f} at list price"
              + (f"; {cs['refusals']} refused" if cs.get("refusals") else "")
              + (f"; {cs['bad_replies']} replies unusable" if cs.get("bad_replies") else "")
              + (f"; {cs['fallback_replies']} answered by a fallback model" if cs.get("fallback_replies") else ""))
    if local:
        ls = st.get("local") or {}
        print(f"     {rewriter_spec()['label']}: {ls.get('requests', 0)} requests"
              + (f", {ls['input_tokens']:,} tokens in, {ls['output_tokens']:,} out" if ls.get("output_tokens") else "")
              + (f", billed by {rewriter_spec()['server']['label']} at its own prices"
                 if rewriter_spec()["server"]["cloud"] else "")
              + (f"; {ls['bad_replies']} replies unusable" if ls.get("bad_replies") else "")
              + (f"; this model takes no {' or '.join(sorted(_LOCAL['no']))} setting, so it was left out"
                 if _LOCAL["no"] else ""))
    event("result", sample=name, passed=row["passed"], detector_pass=row["detector_pass"],
          rounds=st["rounds"], prob_start=row["prob_start"], prob_final=row["prob_final"],
          chars=st["chars"], seconds=row["seconds_active"], numbers_changed=c["numbers_changed"],
          names_lost=c["names_lost"], junk=c["junk_fragments"], stable_now=row["stable_now"],
          noop_attempts=st["noop_rounds"], threshold=th, stop=st.get("stop"),
          best_round=(st.get("best") or {}).get("round"), rewriter=CONFIG["rewriter"],
          judges_start=j0, judges_final=j1, usd=row["rewriter_usd"] if cloud else None)
    if not clean:
        # counts only: the lists themselves are sample text, kept in the log's final record
        print(f"     content damage: {len(c['numbers_missing'])} numbers missing, "
              f"{len(c['numbers_added'])} added, {c['names_lost']} names lost, "
              f"{c['junk_fragments']} junk ({len(c['nonwords'])} non-words, "
              f"{len(c['new_fragments'])} fragments, {len(c['new_duplicates'])} duplicates, "
              f"{len(c['junk_tokens'])} tokens). Details: {log_path.name}, final record")
    return log_path


# ---------------------------------------------------------------- modes

def mode_estimate(samples, args):
    per = 1 + ROUND_CEILING + args.stability_repeats
    print(f"Estimate (no API calls). Each round scores the text once. A run stops at the pass line, after "
          f"{STALL_ROUNDS} rounds in a row without a new lowest score, or at {ROUND_CEILING} rounds, so the "
          f"worst case per sample is {per} scorings (1 original + {ROUND_CEILING} rounds + "
          f"{args.stability_repeats} stability), x{COST_MARGIN} for rewrite growth. Most runs stop far sooner.\n")
    print(f"{'sample':<12}{'words':>7}{'chars':>9}{'per round':>11}{'worst':>11}  provenance")
    done = done_samples()
    total = 0
    for s in samples:
        chars = len(s["text"])
        worst = int(chars * per * COST_MARGIN)
        paused = (STATE_DIR / f"{s['name']}.json").exists()
        skip = (" (stopped partway, will resume)" if paused
                else " (already in results.csv, will be skipped)" if s["name"] in done else "")
        if paused or s["name"] not in done:
            total += worst
        print(f"{s['name']:<12}{len(s['text'].split()):>7}{chars:>9,}{int(chars * COST_MARGIN):>11,}{worst:>11,}"
              f"  {s['provenance']}{skip}")
    print(f"\nTotal worst case for samples still to run: {total:,} chars")
    print(f"Against the documented free trial ({DOC_TRIAL_DAILY:,}/day, {DOC_TRIAL_MONTHLY:,}/month): "
          f"about {max(1, -(-total // DOC_TRIAL_DAILY))} day(s); "
          f"{'fits' if total <= DOC_TRIAL_MONTHLY else 'does NOT fit'} in one month.")
    print("These are documented defaults. Run `./run.sh --status` for your key's real numbers.")
    if args.char_budget:
        print(f"--char-budget {args.char_budget:,}: {'enough' if total <= args.char_budget else 'NOT enough'} "
              f"for the worst case.")


def log_threshold(log_path):
    """The pass line a run used, from its log's config record (the first line). Runs logged
    before that record existed used the default."""
    try:
        with open(log_path, encoding="utf-8", errors="replace") as f:
            first = json.loads(f.readline() or "{}")
        th = first.get("threshold") if first.get("round") == "config" else None
        if isinstance(th, (int, float)) and not isinstance(th, bool) and 0 < th < 1:
            return float(th)
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_THRESHOLD


def row_threshold(row):
    """The pass line of a results row's run (outputs/NAME__RUN.txt has its log at logs/NAME__RUN.jsonl).
    Re-checks and the summary judge each run by its own line, never by today's setting."""
    return log_threshold(LOG_DIR / (Path(row.get("output_file") or "").stem + ".jsonl"))


def pct(th):
    return f"{th * 100:g}%"


def mode_summary():
    rows = read_rows(CSV_PATH)
    stab = read_rows(STAB_PATH)
    if not rows:
        print("results.csv is empty.")
        return
    print(f"{'sample':<10}{'passed':>7}{'rounds':>7}{'start':>8}{'final':>8}{'line':>6}{'#chg':>6}{'names':>6}"
          f"{'chars':>9}{'secs':>8}  pass held")
    for r in rows:
        th = row_threshold(r)
        checks = sorted((float(x["hours_since_pass"]), float(x["ai_prob"]))
                        for x in stab if x["output_file"] == r["output_file"])
        if r["detector_pass"] != "yes":
            held = "n/a (never passed)"
        elif not checks:
            held = "not re-checked yet"
        else:
            flip = next((h for h, p in checks if p >= th), None)
            last_ok = max((h for h, p in checks if p < th and (flip is None or h < flip)), default=0)
            if flip is None:
                held = f"still human after {checks[-1][0]:g}h ({len(checks)} checks)"
            elif flip == 0:
                held = "flipped back to AI on an immediate re-score (pass not stable)"
            else:
                held = f"flipped back to AI between {last_ok:g}h and {flip:g}h"
        print(f"{r['sample']:<10}{r['passed']:>7}{r['rounds_used']:>7}{r['prob_start']:>8}"
              f"{r['prob_final']:>8}{pct(th):>6}{r['numbers_changed']:>6}{r['names_lost']:>6}{r['chars_used']:>9}"
              f"{r['seconds_active']:>8}  {held}")
    if any(r.get("rewriter") for r in rows):
        print("\nRewriter and judges (judges score each round but never steer; start -> final, "
              "higher = more AI-like):")
        w = max(10, 2 + max(len(r.get("rewriter") or "t5") for r in rows))
        print(f"{'sample':<10}{'rewriter':<{w}}" + "".join(f"{j['label']:<24}" for j in judges.SPECS)
              + "Claude cost")
        for r in rows:
            cells = [f"{r.get(j['id'] + '_start') or '–'} -> {r.get(j['id'] + '_final') or '–'}"
                     if r.get(j["id"] + "_start") or r.get(j["id"] + "_final") else "–" for j in judges.SPECS]
            usd = r.get("rewriter_usd")
            print(f"{r['sample']:<10}{(r.get('rewriter') or 't5'):<{w}}" + "".join(f"{c:<24}" for c in cells)
                  + (f"about ${float(usd):.4f}" if usd else ""))


TABLE_DIR = RESULTS / "tables"
PLOT_DIR = RESULTS / "plots"


def _fmt(v, spec=""):
    if v is None or v == "":
        return "–"
    return format(v, spec) if spec else str(v)


def render_run(log_path):
    """Per-round table + plot for one run log, at the pass line that run used. Works on logs
    written before the timing and no-op fields existed (those cells show '–')."""
    th = log_threshold(log_path)
    steps = [json.loads(l) for l in log_path.read_text().splitlines() if l.strip()]
    config = next((s for s in steps if s.get("round") == "config"), {})
    final = next((s for s in steps if s.get("round") == "final"), {})
    rows, cum = [], 0
    for s in steps:
        if s.get("round") in ("config", "final"):
            continue
        chars = s.get("chars") or 0
        cum = s.get("cum_chars", cum + chars)
        p = s.get("ai_prob")
        rs = s.get("rewritten_sentences") or []
        if s.get("round") == 0:
            what = "original scored"
        elif s.get("round") == "stability":
            what = s.get("action", "re-score")
        else:
            what = s.get("action", "")
            if rs:
                same = sum(r["before"].strip() == r["after"].strip() for r in rs)
                what += f": {len(rs)} sentences (picked at p={', '.join(str(r['prob_before']) for r in rs)})"
                if same:
                    what += f"; {same}/{len(rs)} came back unchanged"
            if s.get("word_change_share") is not None:
                what += f"; {s['word_change_share']:.1%} of words changed"
            fl = s.get("fact_lock")
            if fl:
                what += (f"; fact lock: {fl['accepted_first_try'] + fl['accepted_after_retry']} rewritten "
                         f"({fl['accepted_after_retry']} after retry), {fl['kept_original']} kept original")
        if s.get("rewriter_noop"):
            rnd_label, what = "noop", what + " -> REWRITER NO-OP, not counted"
        elif rs and all(r["before"].strip() == r["after"].strip() for r in rs):
            rnd_label, what = str(s.get("round")), what + " (no-op; logged before no-op detection)"
        else:
            rnd_label = str(s.get("round"))
        rows.append({"round": rnd_label, "attempt": s.get("attempt"), "ai_prob": p,
                     "judges": s.get("judges") or {},
                     "class": s.get("classification") or ("human" if p is not None and p < th else "ai"),
                     "what": what, "chars": chars, "cum": cum,
                     "load": s.get("model_load_s"), "gcalls": s.get("generate_calls"),
                     "gen": s.get("generate_s"), "rw": s.get("rewrite_s"), "api": s.get("api_s")})

    sample = log_path.stem.rsplit("__", 1)[0]
    jcols = [(j["id"], j["label"]) for j in config.get("judges") or []]
    lines = [f"# {log_path.stem}", ""]
    if config:
        lines += [f"Rewriter: {config.get('rewriter')} | model {config.get('model')} | device "
                  f"{final.get('device') or config.get('device_requested')} (CUDA {config.get('gpu_cuda')}, "
                  f"MPS {config.get('gpu_mps')}) | batch {config.get('batch_size')} | seed {config.get('seed')} | "
                  f"round ceiling {config.get('round_ceiling', config.get('max_rounds'))} | stall after {config.get('stall_rounds', '–')} | top-k {config.get('top_k')} | threshold {config.get('threshold')}"]
        if jcols:
            lines += [f"Judges (score each round, never steer; higher = more AI-like): "
                      + ", ".join(f"{lbl} ({j['repo']}@{j['revision'][:7]})" for (_, lbl), j in
                                  zip(jcols, config["judges"]))]
        lines += [""]
    else:
        lines += ["Rewriter: texthumanizer 1.1.3 pipeline call on CPU (before the repair; no config record, "
                  "no timing fields)", ""]
    lines += ["| round | ai_prob | class | " + "".join(f"{lbl} | " for _, lbl in jcols)
              + "what was rewritten | chars | cum. chars | load s | gen calls | gen s | rewrite s | API s |",
              "|---|---|---|" + "---|" * len(jcols) + "---|---|---|---|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['round']} | {_fmt(r['ai_prob'], '.4f')} | {r['class']} | "
                     + "".join(f"{_fmt(r['judges'].get(jid), '.3f')} | " for jid, _ in jcols)
                     + f"{r['what']} | "
                     f"{r['chars']:,} | {r['cum']:,} | {_fmt(r['load'])} | {_fmt(r['gcalls'])} | "
                     f"{_fmt(r['gen'])} | {_fmt(r['rw'])} | {_fmt(r['api'])} |")
    # content check on the saved output, with the current check rules
    out_file = OUT_DIR / f"{log_path.stem}.txt"
    src_file = CORPUS / f"{sample}.txt"
    if out_file.exists() and src_file.exists():
        c = corruption(src_file.read_text(encoding="utf-8"), out_file.read_text(encoding="utf-8"))
        # counts only (this table is printed and saved): the damaged items are in the run log
        lines += ["", f"Final output content check (current rules): numbers changed {c['numbers_changed']} "
                  f"({len(c['numbers_added'])} added), names lost {c['names_lost']}, "
                  f"junk {c['junk_fragments']} ({len(c['nonwords'])} non-words, {len(c['new_fragments'])} "
                  f"new fragments, {len(c['new_duplicates'])} duplicates, {len(c['junk_tokens'])} tokens). "
                  f"Details: results/logs/{log_path.name}, final record"]
    if final.get("timing_totals"):
        t = final["timing_totals"]
        lines += [f"Totals: model load {t['load_s']:.1f}s, {t['generate_calls']} generate() calls in "
                  f"{t['generate_s']:.1f}s ({t['sentences_generated']} sentences, "
                  f"{t['sentences_skipped_short']} skipped as <4 words), seconds_active {final.get('seconds_active')}"]
    if final.get("fact_lock_totals"):
        fl = final["fact_lock_totals"]
        why = ", ".join(f"{k[9:]} {v}" for k, v in fl.items() if k.startswith("rejected_") and v)
        lines += [f"Fact lock: {fl['accepted_first_try']} sentences rewritten first try, "
                  f"{fl['accepted_after_retry']} after retry, {fl['kept_original']} kept original, "
                  f"{fl['short_verbatim']} too short to rewrite; refusals: {why or 'none'}"]
    TABLE_DIR.mkdir(parents=True, exist_ok=True)
    md = TABLE_DIR / f"{log_path.stem}.md"
    md.write_text("\n".join(lines) + "\n")

    # plot: ai_prob and cumulative chars per counted round (+ stability re-scores)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    pts = [(i, r) for i, r in enumerate(r for r in rows if r["round"] != "noop")]
    if not pts:
        raise ValueError("this run has no scored rounds (it was stopped before its first score)")
    labels = [r["round"] if r["round"] != "stability" else "stab" for _, r in pts]
    xs = list(range(len(pts)))
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 6.5), sharex=True)
    a1.plot(xs, [r["ai_prob"] for _, r in pts], marker="o", color="#2f5d8a", label="Sapling (steers)")
    for (jid, lbl), colour in zip(jcols, ("#c9822b", "#7a5aa6", "#4d7c4a")):
        ys = [r["judges"].get(jid, float("nan")) for _, r in pts]
        a1.plot(xs, ys, marker=".", linestyle="--", color=colour, label=f"{lbl} (judge)")
    if jcols:
        a1.legend(fontsize=7, loc="best")
    a1.axhline(th, color="#b0413e", linestyle="--", linewidth=1)
    a1.text(xs[-1], th + 0.015, f"human below {pct(th)}", color="#b0413e", ha="right", fontsize=8)
    a1.set_ylim(0, 1.02)
    a1.set_ylabel("AI score" if jcols else "Sapling ai_prob")
    a1.set_title(f"{log_path.stem}: score by round")
    a2.plot(xs, [r["cum"] for _, r in pts], marker="o", color="#4d7c4a")
    a2.set_ylabel("cumulative chars charged")
    a2.set_xticks(xs, labels)
    a2.set_xlabel("round")
    for a in (a1, a2):
        a.grid(alpha=0.3)
        a.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    PLOT_DIR.mkdir(parents=True, exist_ok=True)
    png = PLOT_DIR / f"{log_path.stem}.png"
    fig.savefig(png, dpi=130)
    plt.close(fig)
    return md, png, "\n".join(lines)


def _has_scores(path):
    """True if a run log holds a scored round (a run stopped before its first score doesn't)."""
    try:
        with path.open(encoding="utf-8", errors="replace") as f:
            return any('"ai_prob"' in line for line in f)
    except OSError:
        return False


def mode_table(target):
    logs = sorted(LOG_DIR.glob("*.jsonl"))
    if target and target != "all":
        logs = [l for l in logs if target in l.stem]
        mine = [l for l in logs if l.stem.rsplit("__", 1)[0] == target]
        if mine:   # a sample name: its latest run that scored something (as the web page shows)
            logs = [max([l for l in mine if _has_scores(l)] or mine, key=lambda l: l.stem)]
    if not logs:
        sys.exit(f"no run logs match {target!r} in {LOG_DIR}")
    if len(logs) > 1:
        logs = [l for l in logs if _has_scores(l)]   # "all": runs stopped before scoring have no table
    for lp in logs:
        try:
            md, png, text = render_run(lp)
        except ValueError as e:
            print(f"{lp.stem}: {e}")
            continue
        print(text)
        print(f"\n  table: {md.relative_to(ROOT)}\n  plot:  {png.relative_to(ROOT)}\n")


RECHECK_EVERY_H = 20   # the plain run re-checks a passed output once it's this long since its last check


def _hours_since(iso):
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 3600


def mode_recheck(args, key, budget, due_only=False):
    """Re-score passed outputs, to measure how long the pass stays up. due_only: just those
    whose last check (or run) is at least RECHECK_EVERY_H hours old."""
    rows = [r for r in read_rows(CSV_PATH) if r["detector_pass"] == "yes"]
    if args.only:
        rows = [r for r in rows if r["sample"] in args.only]
    if due_only:
        stab = read_rows(STAB_PATH)
        def last_check(r):
            times = [x["check_time"] for x in stab if x["output_file"] == r["output_file"]]
            return min((_hours_since(x) for x in times + [r["timestamp"]]), default=1e9)
        rows = [r for r in rows if last_check(r) >= RECHECK_EVERY_H]
    if not rows:
        print("No passed outputs due for a re-check." if due_only else "No passed outputs to re-check.")
        return
    for r in rows:
        text = (RESULTS / r["output_file"]).read_text(encoding="utf-8")
        res = score(text, key, budget)
        hours = (datetime.now(timezone.utc) - datetime.fromisoformat(r["timestamp"])).total_seconds() / 3600
        verdict = "human" if res["ai_prob"] < row_threshold(r) else "ai"   # the run's own pass line
        _append_row(STAB_PATH, STAB_COLUMNS, {
            "sample": r["sample"], "output_file": r["output_file"], "check_time": now_iso(),
            "hours_since_pass": round(hours, 2), "ai_prob": round(res["ai_prob"], 4),
            "verdict": verdict, "detector_version": res["version"] or "", "chars_used": res["chars"]})
        if not res["chars"]:
            print(f"  {r['sample']}: Sapling charged 0 chars for this re-check (a cached answer?)")
        event("recheck", sample=r["sample"], hours=round(hours, 2), ai_prob=round(res["ai_prob"], 4),
              verdict=verdict, chars=res["chars"])
        print(f"  {r['sample']}: {hours:.1f}h after pass -> ai_prob={res['ai_prob']:.4f} ({verdict})"
              f"{'  detector version changed' if res['version'] and res['version'] != r['detector_version'] else ''}")


SAMPLE_NAME_RE = re.compile(r"^S(\d+)$")
SAFE_NAME_RE = re.compile(r"^(?!.*__)[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")   # files are NAME__RUN
PROV_FIELDS = ("genre", "topic", "generated_by", "model", "prompt", "created", "source", "notes")


class AddRefused(ValueError):
    """add_bytes refused the sample; the message says why (never quotes the text). `existing` names
    the sample it duplicates, if that was the reason."""

    def __init__(self, msg, existing=None):
        super().__init__(msg)
        self.existing = existing


ADD_LOCK = RESULTS / ".add.lock"


def add_bytes(data, added_from, name=None, fields=None):
    """Put sample bytes into the corpus as the next free S-number (or `name`), fingerprint them and
    write the provenance entry. Fields not given are recorded as "not kept" (a gap, never a guess).
    Used by `./run.sh add` and by the web page. Returns counts only, never the text.
    Adds wait for each other (two at once could pick the same S-number); they don't wait for runs."""
    RESULTS.mkdir(parents=True, exist_ok=True)
    with open(ADD_LOCK, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _add_bytes(data, added_from, name, fields or {})


def _add_bytes(data, added_from, name, fields):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AddRefused(f"{added_from} isn't UTF-8 text.")
    if not text.strip():
        raise AddRefused(f"{added_from} is empty.")
    sha = hashlib.sha256(data).hexdigest()
    prov = json.loads(PROVENANCE.read_text()) if PROVENANCE.exists() else {}
    for k, v in prov.items():
        if isinstance(v, dict) and v.get("sha256") == sha:
            raise AddRefused(f"{added_from} is already in the corpus as {k} (same fingerprint). "
                             f"Run it with: ./run.sh --only {k}", existing=k)
    if name:
        if not SAFE_NAME_RE.match(name):
            raise AddRefused(f"{name!r} can't be a sample name: use up to 40 letters, digits, - or _, "
                             f"starting with a letter or digit, and no double underscore.")
        if name in prov or (CORPUS / f"{name}.txt").exists():
            raise AddRefused(f"{name} is already taken.")
    else:
        used = [int(m.group(1)) for k in list(prov) + [f.stem for f in CORPUS.glob("*.txt")]
                if (m := SAMPLE_NAME_RE.match(k))]
        name = f"S{max(used, default=0) + 1}"
    CORPUS.mkdir(parents=True, exist_ok=True)
    (CORPUS / f"{name}.txt").write_bytes(data)
    entry = {"file": f"{name}.txt", "added_from": added_from}
    for f in PROV_FIELDS:
        v = (fields.get(f) or "").strip()
        if f == "notes":
            if v:
                entry[f] = v
        else:
            entry[f] = v if v else "not kept"
    entry["sha256"] = sha
    entry["added"] = now_iso()
    prov[name] = entry
    tmp = PROVENANCE.with_suffix(".tmp")
    tmp.write_text(json.dumps(prov, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, PROVENANCE)
    gaps = [f for f in ("model", "prompt") if entry[f] == "not kept"]
    return {"name": name, "words": len(text.split()), "chars": len(text), "sha256": sha,
            "provenance": ("partial: " + ", ".join(g + " not kept" for g in gaps)) if gaps else "complete"}


def add_sample(args):
    """`./run.sh add FILE`: check the file, then add_bytes. The text is never printed.
    Returns the sample name."""
    src = Path(args.add).expanduser()
    if not src.is_file():
        sys.exit(f"add: no such file: {src}")
    if src.suffix.lower() not in (".txt", ".md"):
        sys.exit(f"add: {src.name} isn't a .txt or .md file. Save the text as .txt and add that.")
    try:
        a = add_bytes(src.read_bytes(), src.name, args.name, {f: getattr(args, f) for f in PROV_FIELDS})
    except AddRefused as e:
        sys.exit(f"add: {e}")
    print(f"[{a['name']}] added from {src.name}: {a['words']} words, {a['chars']:,} chars, "
          f"fingerprint {a['sha256'][:12]}…, provenance {a['provenance']}")
    event("added", sample=a["name"], words=a["words"], chars=a["chars"])
    return a["name"]


RUN_LOCK = RESULTS / ".run.lock"
_LOCK_FH = None


def take_run_lock(after=""):
    """One run at a time across the terminal, the chat and the web page: two runs writing
    results.csv and the checkpoints at once would mix them up. Released when the process exits."""
    global _LOCK_FH
    RESULTS.mkdir(parents=True, exist_ok=True)
    _LOCK_FH = open(RUN_LOCK, "w")
    try:
        fcntl.flock(_LOCK_FH, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("Another bench run is in progress (from the terminal, the chat or the web page). "
                 + (after or "Try again when it finishes."))


def load_env():
    """Put KEY=VALUE lines from .env (next to bench.py) into the environment, without
    overriding anything already set. Values are never printed."""
    p = ROOT / ".env"
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


DEFAULT_THRESHOLD, MIN_THRESHOLD, MAX_THRESHOLD = 0.5, 0.1, 0.5   # --threshold, the pass line


def threshold_arg(v):
    """The pass line as 0.3, 30 or 30%: a round passes when ai_prob is below it."""
    s = str(v).strip()
    try:
        x = float(s[:-1] if s.endswith("%") else s)
    except ValueError:
        raise argparse.ArgumentTypeError(f"the pass line must be a number such as 30% or 0.3, not {v!r}")
    if s.endswith("%") or x > 1:
        x /= 100
    x = round(x, 4)
    if not MIN_THRESHOLD <= x <= MAX_THRESHOLD:   # (also refuses nan)
        raise argparse.ArgumentTypeError(f"the pass line must be between {pct(MIN_THRESHOLD)} and "
                                         f"{pct(MAX_THRESHOLD)} (got {v})")
    return x


def no_rounds_arg(v):
    raise argparse.ArgumentTypeError(
        f"there is no round setting: a run stops at the pass line (--threshold), after {STALL_ROUNDS} rounds "
        f"in a row without a new lowest score, or at {ROUND_CEILING} rounds")


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "add":      # `./run.sh add FILE ...` = --add FILE
        sys.argv[1] = "--add"
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--estimate", action="store_true", help="show char cost per sample; no API calls")
    ap.add_argument("--status", action="store_true", help="show your key's real quota and exit")
    ap.add_argument("--summary", action="store_true", help="print results + pass durations; no API calls")
    ap.add_argument("--recheck", action="store_true", help="re-score passed outputs (stability over time)")
    ap.add_argument("--max-rounds", type=no_rounds_arg, help=argparse.SUPPRESS)   # gone: explains why
    ap.add_argument("--char-budget", type=int, default=None, help="max chars this run may spend")
    ap.add_argument("--only", nargs="+", metavar="SAMPLE", help="sample name(s), e.g. S1")
    ap.add_argument("--stability-repeats", type=int, default=2, help="re-scores right after a pass")
    ap.add_argument("--top-k", type=int, default=3, help="sentences rewritten per sentence round")
    ap.add_argument("--threshold", type=threshold_arg, default=DEFAULT_THRESHOLD, metavar="LINE",
                    help=(f"the pass line: a round passes when its AI score is below it (default "
                          f"{pct(DEFAULT_THRESHOLD)}, {pct(MIN_THRESHOLD)}-{pct(MAX_THRESHOLD)}; give 30% or 0.3). "
                          f"Re-checks and the summary judge each run by the line it ran with").replace("%", "%%"))
    ap.add_argument("--rewriter", default="t5", metavar="NAME",
                    help="who rewrites: t5 = the paraphraser on this computer (default); opus, sonnet or "
                         "haiku = Claude Opus 5.5, Sonnet 5.5 or Haiku 5.5 in Anthropic's cloud (the sentences "
                         "being rewritten are sent to Anthropic; needs an Anthropic key, added with ./setup.sh); "
                         "SERVER:MODEL = a model of your own in a local model app, such as ollama:qwen3:4b or "
                         "lmstudio:MODEL, or a model at another cloud service: openai:MODEL, gemini:MODEL or "
                         "openrouter:MODEL (the sentences being rewritten are sent to that service; needs its "
                         "key, added with ./setup.sh --key openai and so on). See --rewriters and --models")
    ap.add_argument("--rewriters", action="store_true",
                    help="list the rewriters you can pick now, with the models your local model apps have (free)")
    ap.add_argument("--models", metavar="SERVER",
                    help="list the models one server or cloud service has, such as --models openai (free: no "
                         "text sent)")
    ap.add_argument("--check-key", metavar="NAME",
                    help="check a cloud rewriter's key: anthropic, openai, gemini or openrouter (free: no text sent)")
    ap.add_argument("--key-info", metavar="NAME", help=argparse.SUPPRESS)
    ap.add_argument("--no-judges", dest="judges", action="store_false",
                    help="don't score rounds with the free local judges (judges.py)")
    ap.add_argument("--check-claude", action="store_true",
                    help="check the Anthropic key and which Claude rewriters it can use (free: no text sent)")
    ap.add_argument("--seed", type=int, default=0, help="T5 sampling seed (reproducibility)")
    ap.add_argument("--device", default="auto", choices=["auto", "mps", "cuda", "cpu"],
                    help="where T5 runs (auto = CUDA, else Apple GPU/MPS, else CPU)")
    ap.add_argument("--batch-size", type=int, default=32,
                    help="sentences per generate() call (1 = one sentence at a time)")
    ap.add_argument("--fact-retries", type=int, default=2,
                    help="times a sentence the fact lock refused is generated again before "
                         "its original wording is kept")
    ap.add_argument("--rerun", action="store_true",
                    help="run samples again even if they already have a row (adds a new row)")
    ap.add_argument("--table", nargs="?", const="all", metavar="SAMPLE_OR_RUN",
                    help="per-round table + plot from run logs (no API calls)")
    ap.add_argument("--note", nargs=2, metavar=("RUN", "TEXT"),
                    help="set the notes cell of one row (RUN = run id or output file)")
    ap.add_argument("--no-recheck", action="store_true",
                    help="plain run only: skip the re-checks that are due")
    g = ap.add_argument_group("adding a sample: ./run.sh add FILE [fields]  (copies it in, records "
                              "provenance, then runs it; fields left out are recorded as 'not kept')")
    g.add_argument("--add", metavar="FILE", help=argparse.SUPPRESS)
    g.add_argument("--name", help="sample name (default: next free S-number)")
    g.add_argument("--no-run", action="store_true", help="add the sample but don't run it yet")
    for f in PROV_FIELDS:
        g.add_argument(f"--{f.replace('_', '-')}", dest=f, metavar="TEXT", help=f"provenance: {f}")
    args = ap.parse_args()
    signal.signal(signal.SIGINT, signal.default_int_handler)   # quick actions: Ctrl+C as usual

    if args.summary:
        return mode_summary()
    if args.table:
        return mode_table(args.table)
    if args.note:
        take_run_lock()
        return set_note(*args.note)
    if args.check_claude:
        return check_claude()
    if args.rewriters:
        return mode_rewriters()
    if args.models:
        return mode_models(args.models)
    if args.check_key:
        return mode_check_key(args.check_key)
    if args.key_info:
        return mode_key_info(args.key_info)
    try:
        resolve_rewriter(args.rewriter)
    except ValueError as e:
        sys.exit(str(e))
    plain = not (args.add or args.only or args.recheck or args.status or args.estimate)
    runs = not (args.status or args.estimate)
    if runs:
        signal.signal(signal.SIGINT, _ask_stop)
        signal.signal(signal.SIGTERM, _force_stop)
        signal.signal(signal.SIGHUP, _force_stop)      # Terminal window closed
        if EVENTS:
            watch_parent()
        if _EARLY_STOP:
            _ask_stop(signal.SIGINT, None)
    if args.add:
        name = add_sample(args)
        if args.no_run:
            print(f"Not run yet (--no-run). Run it with: ./run.sh --only {name}")
            return
        args.only = [name]
        take_run_lock(f"{name} is added; run it with ./run.sh --only {name} when that one finishes.")
    elif runs:
        take_run_lock()
    samples = load_corpus(args.only)
    if args.estimate:
        return mode_estimate(samples, args)

    load_env()
    key = os.environ.get("SAPLING_API_KEY")
    if not key:
        sys.exit("SAPLING_API_KEY is not set. Run ./setup.sh to add your key (it goes in .env next to run.sh).")

    print("Account status (not billed):")
    raw = account_status(key)
    if raw is None:
        if args.char_budget is None:
            sys.exit("Could not read account status, so the real allowance is unknown. "
                     "Rerun with --char-budget N to run against a cap you choose.")
        p = {"remaining_day": None, "remaining_month": None, "api_access": None}
        print("  unknown; using --char-budget only")
    else:
        p = parse_status(raw)
        print_status(p)
        event("quota", **{k: p[k] for k in ("api_access", "daily_limit", "used_today", "remaining_day",
                                            "resets_at", "monthly_quota", "used_month",
                                            "remaining_month", "month_start")})
    if args.status:
        return
    if p.get("api_access") is False:
        sys.exit(f"API access is blocked ({p.get('blocked_reason')}). "
                 f"Retry in {fmt_secs(p['retry_after']) if p.get('retry_after') else 'unknown time'}.")
    budget = Budget(p.get("remaining_day"), p.get("remaining_month"), args.char_budget)
    if not args.recheck:
        configure(device=args.device, seed=args.seed, batch_size=args.batch_size,
                  fact_retries=args.fact_retries, rewriter=args.rewriter)
        spec = rewriter_spec()
        if spec["kind"] == "local":
            check_local(spec)
            sv = spec["server"]
            print(f"Rewriter: {rewriter_id()}\n  " + (
                f"the sentences being rewritten are sent to {sv['label']} ({sv['host']}) with this bench's own "
                f"key for it, and billed to that key" if sv["cloud"]
                else f"the sentences being rewritten are sent to {sv['host']}, a server on another computer"
                if sv["remote"] else f"runs in {sv['label']} on this computer at {sv['url']}; nothing more leaves it")
                + f"; seed {args.seed}, fact retries {args.fact_retries}")
        elif spec["kind"] == "claude":
            if not claude_key():
                sys.exit(f"The {spec['label']} rewriter needs an Anthropic key. Run ./setup.sh --key anthropic "
                         f"in Terminal (it's typed at a hidden prompt and saved only in .env).")
            print(f"Rewriter: {rewriter_id()}\n  the sentences being rewritten are sent to Anthropic with "
                  f"this bench's own key; fact retries {args.fact_retries}")
        else:
            gi = gpu_info()
            print(f"Rewriter: {REWRITER_ID}\n  device {args.device} (CUDA available: {gi['cuda']}, "
                  f"Apple GPU/MPS available: {gi['mps']}), batch size {args.batch_size}, seed {args.seed}, "
                  f"fact retries {args.fact_retries}")
        print("Judges: " + (", ".join(j["label"] for j in judges.SPECS) + " (free, on this computer; "
                            "they score, Sapling steers)" if args.judges else "off (--no-judges)"))
    print(f"Spendable this run: {budget.available():,} chars\n" if budget.available() is not None
          else "Spendable this run: no cap reported\n")

    try:
        if args.recheck:
            return mode_recheck(args, key, budget)
        done = done_samples()
        for s in samples:
            check_stop()
            name = s["name"]
            if s["provenance"] == "MISSING":
                print(f"[{name}] SKIPPED: no entry in corpus/provenance.json. Add one, then rerun.")
                event("skip", sample=name, reason="no provenance entry")
                continue
            if name in done and not args.rerun and not (STATE_DIR / f"{name}.json").exists():
                # (a checkpoint means a run of it was stopped partway: that one is finished, not skipped)
                print(f"[{name}] already in results.csv, skipping (resume-safe)")
                event("skip", sample=name, reason="already run")
                continue
            resuming = (STATE_DIR / f"{name}.json").exists()
            # enough for the original and STALL_ROUNDS rounds, the shortest run that doesn't pass;
            # a run that outlasts the allowance stops cleanly and picks up again later
            need = int(len(s["text"]) * (1 + STALL_ROUNDS) * COST_MARGIN)
            avail = budget.available()
            if not resuming and avail is not None and need > avail:
                print(f"[{name}] needs at least ~{need:,} chars to get going (the original and "
                      f"{STALL_ROUNDS} rounds), only {avail:,} left. Stopping before starting it.")
                event("stopped", reason=f"{name} needs at least ~{need:,} characters to get going, "
                      f"only {avail:,} left", spent=budget.spent)
                break
            if s["provenance"] != "yes":
                print(f"[{name}] provenance {s['provenance']} (running; recorded in CSV)")
            print(f"[{name}] {len(s['text'].split())} words, {len(s['text']):,} chars")
            eff = {**{k: getattr(args, k) for k in SETTING_KEYS}, **(saved_settings(name) if resuming else {})}
            event("sample", sample=name, words=len(s["text"].split()), chars=len(s["text"]),
                  max_rounds=ROUND_CEILING, threshold=eff["threshold"], resuming=resuming)
            log_path = run_sample(s, args, key, budget)
            if log_path is None:
                continue
            try:
                _, png, text = render_run(log_path)
                print("\n" + text + f"\n  plot: {png.relative_to(ROOT)}")
            except Exception as e:   # the table is a view; never lose a finished run over it
                print(f"  (table/plot not rendered: {e})")
        if plain and not args.no_recheck:
            print("\nRe-checks due (passed outputs not checked in the last "
                  f"{RECHECK_EVERY_H}h):")
            mode_recheck(args, key, budget, due_only=True)
    except StopRun as e:
        print(f"\nSTOPPED CLEANLY: {e}")
        print(f"Spent this run: {budget.spent:,} chars. Rerun the same command later to continue.")
        event("stopped", reason=str(e), spent=budget.spent)
        sys.exit(2)
    except KeyboardInterrupt:
        print(f"\nSTOPPED BY YOU. Spent this run: {budget.spent:,} chars. Progress is checkpointed "
              f"after every scored round; run the same command again to continue.")
        event("stopped", reason="stopped by you", spent=budget.spent)
        sys.exit(130)
    print(f"\nDone. Spent this run: {budget.spent:,} chars.\n")
    event("done", spent=budget.spent)
    mode_summary()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nStopped before anything was scored.")
