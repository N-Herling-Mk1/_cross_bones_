"""
===============================================================================
   CROSSBONES · xb_common.py  (shared by every xb_*.py script)
   -----------------------------------------------------------
   MEMORY + LOG
     <data>/log/events.jsonl   append-only. One JSON line per API call and per
                               decision, stamped with a run id. Never rewritten.
     <data>/cache/<source>/    every API response on disk (keyed by URL hash), so
                               re-runs cost no API calls and can be rebuilt offline.
   HTTP
     get_json(source, url, params)  - per-source throttle, retries on 429/503,
                                      cache first, logs every call.
   All sources used here are free: MusicBrainz, Wikidata, Wikipedia (no key),
   YouTube Data API and Last.fm (free keys). Nothing paid is called.

   .env (next to the scripts):
     XB_CONTACT=you@example.com     required: MusicBrainz/Wikimedia want a contact in the User-Agent
     YT_API_KEY=...                 YouTube fallback links (xb_urls.py) and xb_search.py
===============================================================================
"""

import datetime as dt
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
VERSION = "0.3"

# minimum seconds between requests, per source (MusicBrainz: max 1 req/s per IP)
THROTTLE = {"musicbrainz": 1.1, "wikidata": 0.25, "wikipedia": 0.25, "youtube": 0.0, "lastfm": 0.25}
_last_call = {}


class BudgetExceeded(RuntimeError):
    """Raised when a run has used its allowed number of live (uncached) API calls."""


def env(name, default=""):
    v = os.environ.get(name, "").strip()
    path = os.path.join(HERE, ".env")
    if not v and os.path.exists(path):
        for line in open(path, encoding="utf-8"):
            if line.strip().startswith(name + "="):
                v = line.split("=", 1)[1].split(" #", 1)[0].strip().strip('"').strip("'")   # allow "  # comment"
    return v or default


def user_agent():
    contact = env("XB_CONTACT")
    if not contact or "example.com" in contact:
        raise RuntimeError("Set XB_CONTACT=<your email or project URL> in .env "
                           "(MusicBrainz and Wikimedia require a contact in the User-Agent).")
    return f"CROSSBONES/{VERSION} (non-commercial music research; {contact})"


class Run:
    """One script run: owns the log file, the cache folder and counters."""

    def __init__(self, data_dir, script):
        self.data = data_dir
        self.id = dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self.script = script
        os.makedirs(os.path.join(data_dir, "log"), exist_ok=True)
        os.makedirs(os.path.join(data_dir, "cache"), exist_ok=True)
        self.log_path = os.path.join(data_dir, "log", "events.jsonl")
        self.stats = {"calls": 0, "cache_hits": 0, "errors": 0}
        self.ua = None
        self.max_calls = None            # set by the agent / MCP server: live calls allowed this run
        self.event("run_start", argv=sys.argv[1:])

    def event(self, kind, **fields):
        rec = {"ts": dt.datetime.now().isoformat(timespec="milliseconds"), "run": self.id,
               "script": self.script, "kind": kind, **fields}
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    def end(self, **summary):
        self.event("run_end", **self.stats, **summary)

    # ------------------------------------------------------------------ http
    def get_json(self, source, url, params=None, use_cache=True, secret_params=("key", "api_key")):
        params = dict(params or {})
        full = url + ("?" + urllib.parse.urlencode(params) if params else "")
        public = url + ("?" + urllib.parse.urlencode({k: v for k, v in params.items() if k not in secret_params})
                        if params else "")
        h = hashlib.sha1(public.encode("utf-8")).hexdigest()
        cdir = os.path.join(self.data, "cache", source)
        cpath = os.path.join(cdir, h[:2], h + ".json")
        if use_cache and os.path.exists(cpath):
            self.stats["cache_hits"] += 1
            with open(cpath, encoding="utf-8") as f:
                return json.load(f)["body"]
        if self.max_calls is not None and self.stats["calls"] >= self.max_calls:
            self.event("budget_exceeded", source=source, url=public, max_calls=self.max_calls)
            raise BudgetExceeded(f"live API call budget used up ({self.max_calls}); cached data still works")
        if self.ua is None:
            self.ua = user_agent()
        for attempt in range(5):
            wait = THROTTLE.get(source, 0.5) - (time.time() - _last_call.get(source, 0))
            if wait > 0:
                time.sleep(wait)
            _last_call[source] = time.time()
            t0 = time.time()
            status, body, err = None, None, None
            try:
                req = urllib.request.Request(full, headers={"User-Agent": self.ua, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=30) as r:
                    status, body = r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                status, err = e.code, e.read().decode("utf-8", "replace")[:300]
            except Exception as e:                      # network error, bad JSON, timeout
                err = f"{type(e).__name__}: {e}"
            self.stats["calls"] += 1
            self.event("http", source=source, url=public, status=status, ms=int((time.time() - t0) * 1000),
                       attempt=attempt + 1, error=err)
            if body is not None:
                os.makedirs(os.path.dirname(cpath), exist_ok=True)
                with open(cpath, "w", encoding="utf-8") as f:
                    json.dump({"url": public, "fetched": dt.datetime.now().isoformat(timespec="seconds"),
                               "body": body}, f, ensure_ascii=False)
                return body
            if status in (429, 500, 502, 503, 504) or status is None:
                time.sleep(min(30, 2 ** attempt * 2))  # back off and retry
                continue
            break                                       # 4xx other than 429: don't retry
        self.stats["errors"] += 1
        return None


def bar(i, n, t0, label="", width=28):
    frac = i / n if n else 1.0
    el = max(time.time() - t0, 1e-9)
    eta = el / i * (n - i) if i else 0
    sys.stdout.write(f"\r  [{'#' * int(width * frac)}{'.' * (width - int(width * frac))}] {i}/{n} "
                     f"{frac:5.1%}  ETA {eta / 60:5.1f} min  {label[:40]:<40}")
    sys.stdout.flush()
