"""
===============================================================================
   CROSSBONES · xb_tools.py  (the agent's tools; also served over MCP)
   ------------------------------------------------------------------
   One registry, TOOLS, used by both xb_mcp.py (Claude Desktop / any MCP client)
   and xb_agent.py (local Ollama model). Every tool:
     - takes plain JSON-able arguments and returns a compact dict
     - logs to <data>/log/events.jsonl through the shared Run
     - uses only free sources; live calls count against a budget

   Guardrails built into the tools, not left to the agent:
     - there is no download tool: the agent can't fetch audio
     - add_pick only accepts a track that vet_track did not reject,
       and never one already in your library
     - live API calls stop at XB_MAX_CALLS per session (default 60);
       YouTube searches (100 quota units each) stop at XB_MAX_YT (default 10)
       and only run when YT_API_KEY is set and XB_VET_YOUTUBE is not 0
     - YouTube links come from MusicBrainz first, the YouTube Data API second
       (xb_urls.py); no YouTube page is ever read

   Files it writes in <data>/: picks.json, feedback.jsonl, vet.json,
   corpus/artists/*.json (fetch_artist), rag/ (index updates)
===============================================================================
"""

import datetime as dt
import hashlib
import inspect
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from xb_common import Run, env, BudgetExceeded            # noqa: E402
from xb_library import norm_key                            # noqa: E402
import xb_corpus                                           # noqa: E402
import xb_rag                                              # noqa: E402
import xb_urls                                             # noqa: E402

MB = xb_corpus.MB


# ----------------------------------------------------------------------------- state
class _Box:
    data = "crossbones_data"
    run = None
    lib = None
    index = None

    @classmethod
    def p(cls, *parts):
        return os.path.join(cls.data, *parts)


def init(data_dir="crossbones_data", script="xb_tools", max_calls=None):
    """Point the tools at a data folder and open a logged run. Call once per process."""
    _Box.data = data_dir
    _Box.run = Run(data_dir, script)
    _Box.run.max_calls = max_calls if max_calls is not None else int(env("XB_MAX_CALLS", "60"))
    _Box.lib = None
    _Box.index = None
    xb_urls.reset()
    return _Box.run


def _run():
    if _Box.run is None:
        init()
    return _Box.run


def _lib():
    if _Box.lib is None:
        path = _Box.p("library.json")
        if not os.path.exists(path):
            raise FileNotFoundError("library.json missing: run xb_library.py first")
        _Box.lib = json.load(open(path, encoding="utf-8"))
        _Box.lib["_owned"] = {(norm_key(t["artist"]), norm_key(t["title"])) for t in _Box.lib["tracks"] if t["title"]}
        _Box.lib["_owned_titles"] = {norm_key(t["title"]) for t in _Box.lib["tracks"] if t["title"]}
    return _Box.lib


def _index():
    if _Box.index is None:
        _Box.index = xb_rag.Index(_Box.data)
    return _Box.index


def _load(name, default):
    path = _Box.p(name)
    return json.load(open(path, encoding="utf-8")) if os.path.exists(path) else default


def _save(name, obj):
    with open(_Box.p(name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)


def _owned(artist, title):
    lib = _lib()
    return (norm_key(artist), norm_key(title)) in lib["_owned"]


def _bare(title):
    return re.sub(r"\s*[\(\[].*?[\)\]]\s*", " ", title).strip()


def _cut(text, n=500):
    return text if len(text) <= n else text[: n - 1] + "…"


# ----------------------------------------------------------------------------- tools: library + corpus
def library_profile(top_n: int = 25) -> dict:
    """Summary of the user's own music library: track counts, the artists they own most, and style descriptors."""
    lib = _lib()
    return {"counts": lib["counts"], "top_artists": lib["seeds"]["artists"][:top_n],
            "descriptors": lib["seeds"]["descriptors"][:top_n]}


def library_search(query: str, limit: int = 20) -> dict:
    """Find tracks in the user's library whose artist or title contains the query text."""
    q = query.casefold()
    hits = [{"artist": t["artist"], "title": t["title"], "flags": t["flags"]}
            for t in _lib()["tracks"] if q in t["artist"].casefold() or q in t["title"].casefold()]
    return {"query": query, "total": len(hits), "tracks": hits[:limit]}


def corpus_search(query: str, k: int = 8, exclude_library: bool = False) -> dict:
    """Search the artist corpus (Wikipedia summaries + MusicBrainz/Wikidata facts) by meaning. Returns text
    passages with their source URLs. Use exclude_library=true to find artists the user does not own."""
    try:
        res = _index().query(query, k=k, exclude_library=exclude_library)
    except FileNotFoundError as e:
        return {"error": str(e)}
    _run().event("tool_corpus_search", query=query, k=k, hits=[r["artist"] for r in res])
    return {"query": query, "results": [{"artist": r["artist"], "mbid": r["mbid"], "score": r["score"],
                                         "in_library": r["in_library"], "text": _cut(r["text"]),
                                         "sources": r["sources"]} for r in res]}


def _find_doc(name):
    idx = _load(os.path.join("corpus", "index.json"), {})
    mbid = (idx.get(name) or {}).get("mbid")
    adir = _Box.p("corpus", "artists")
    if mbid and os.path.exists(os.path.join(adir, mbid + ".json")):
        return json.load(open(os.path.join(adir, mbid + ".json"), encoding="utf-8"))
    nk = norm_key(name)
    for fn in os.listdir(adir) if os.path.isdir(adir) else []:
        doc = json.load(open(os.path.join(adir, fn), encoding="utf-8"))
        if norm_key(doc["name"]) == nk or norm_key(doc.get("seed_name", "")) == nk:
            return doc
    return None


def artist_doc(name: str) -> dict:
    """Everything the corpus holds on one artist: genres, influences, related artists, Wikipedia summary, sources."""
    doc = _find_doc(name)
    if not doc:
        return {"error": f"no corpus document for '{name}'. Try fetch_artist."}
    wd = doc.get("wikidata") or {}
    return {"name": doc["name"], "mbid": doc["mbid"], "in_library_tracks": doc.get("library_tracks", 0),
            "type": doc.get("type"), "country": doc.get("country"), "life_span": doc.get("life_span"),
            "genres": doc.get("mb_genres", [])[:10] + [g["label"] for g in wd.get("genres", [])][:10],
            "influenced_by": [x["label"] for x in wd.get("influenced_by", [])][:15],
            "related": [{"name": r["name"], "type": r["type"]} for r in doc.get("related", [])][:20],
            "summary": _cut((doc.get("wikipedia") or {}).get("summary", ""), 900),
            "sources": {k: v.get("url") for k, v in (doc.get("sources") or {}).items()}}


def _feedback_by_artist():
    score = {}
    for p in _load("picks.json", {}).values():
        k = norm_key(p["artist"])
        if p.get("rating") == 1:
            score[k] = score.get(k, 0) + 2
        elif p.get("rating") == -1:
            score[k] = score.get(k, 0) - 3
    return score


def frontier(top_n: int = 25, min_links: int = 1) -> dict:
    """Artists linked to the user's artists (members, collaborations, influences) but not in their library,
    ranked by how many of the user's artists link to them, adjusted by the user's past ratings."""
    front = _load(os.path.join("corpus", "frontier.json"), [])
    fb = _feedback_by_artist()
    rows = []
    for f in front:
        if f["seed_links"] < min_links:
            continue
        adj = fb.get(norm_key(f["name"]), 0)
        if adj <= -6:                       # disliked twice: stop suggesting
            continue
        rows.append({"name": f["name"], "mbid": f.get("mbid"), "score": f["seed_links"] + adj,
                     "seed_links": f["seed_links"], "linked_from": f["linked_from"][:5], "links": f["links"]})
    rows.sort(key=lambda r: -r["score"])
    return {"total": len(rows), "artists": rows[:top_n]}


# ----------------------------------------------------------------------------- tools: network (budgeted)
def fetch_artist(name: str, mbid: str = "") -> dict:
    """Add an artist who is not yet in the corpus (e.g. from frontier): fetches MusicBrainz, Wikidata and
    Wikipedia data, saves the document and adds it to the search index. Costs live API calls."""
    run = _run()
    existing = _find_doc(name)
    if existing:
        return {"status": "already_in_corpus", "name": existing["name"], "mbid": existing["mbid"]}
    try:
        if mbid:
            match, decision = {"mbid": mbid, "name": name}, {"method": "given_mbid", "ambiguous": False}
        else:
            match, decision = xb_corpus.match_artist(run, name, [])
        run.event("match", seed=name, mbid=match and match["mbid"], via="fetch_artist", **decision)
        if not match:
            return {"status": "not_found", "name": name, "alternatives": decision.get("alternatives", [])}
        doc = xb_corpus.build_doc(run, {"name": name, "tracks": 0}, match, decision)
    except BudgetExceeded as e:
        return {"error": str(e)}
    os.makedirs(_Box.p("corpus", "artists"), exist_ok=True)
    with open(_Box.p("corpus", "artists", doc["mbid"] + ".json"), "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
    xb_rag.build(_Box.data, run=run)       # small corpus: a rebuild takes seconds
    _Box.index = None
    return {"status": "added", "name": doc["name"], "mbid": doc["mbid"], "ambiguous": decision.get("ambiguous", False),
            "has_wikipedia": bool(doc.get("wikipedia"))}


def artist_singles(name: str, mbid: str = "", limit: int = 15) -> dict:
    """List an artist's released singles from MusicBrainz (title + first release date): real song titles to
    consider as picks. Costs one live API call if not cached."""
    run = _run()
    if not mbid:
        doc = _find_doc(name)
        mbid = doc["mbid"] if doc else ""
    if not mbid:
        return {"error": f"unknown artist '{name}': run fetch_artist first"}
    try:
        body = run.get_json("musicbrainz", MB + "release-group",
                            {"artist": mbid, "type": "single", "fmt": "json", "limit": 100})
    except BudgetExceeded as e:
        return {"error": str(e)}
    seen, rows = set(), []
    for rg in sorted((body or {}).get("release-groups", []), key=lambda r: r.get("first-release-date") or "9999"):
        t = _bare(rg.get("title", ""))
        if t and norm_key(t) not in seen:
            seen.add(norm_key(t))
            rows.append({"title": t, "first_release": rg.get("first-release-date", ""), "owned": _owned(name, t)})
    return {"artist": name, "mbid": mbid, "total": len(rows), "singles": rows[:limit]}


def vet_track(artist: str, title: str) -> dict:
    """Prove a song exists before recommending it, and find its YouTube link. Check 1: MusicBrainz recording
    search (strict artist + title match); its YouTube link, if editors attached one. Check 2 (only if a YouTube
    key is set, and only when check 1 gave no link): strict match on a YouTube Data API search. Verdict:
    confirmed, youtube_only, or rejected. Results are cached and logged."""
    run = _run()
    cache = _load("vet.json", {})
    key = f"{norm_key(artist)}|{norm_key(_bare(title))}"
    if key in cache and "url_source" in cache[key]:          # pre-0.3 entries have no link step: redo those
        return {**cache[key], "cached": True}
    try:
        matches = xb_urls.mb_matches(run, artist, title, norm_key, _bare)
        link = xb_urls.resolve(run, artist, title, norm_key, _bare, matches=matches)
    except BudgetExceeded as e:
        return {"error": str(e)}
    mb_ok = bool(matches)
    yt_ok = link["url_source"] == "youtube_api"
    verdict = "confirmed" if mb_ok else "youtube_only" if yt_ok else "rejected"
    res = {"artist": artist, "title": title, "verdict": verdict,
           "musicbrainz": {"ok": True, **matches[0]} if mb_ok else {"ok": False},
           "video": link["url"], "video_id": link["video_id"], "url_source": link["url_source"],
           "channel": link.get("channel", ""), "topic_channel": link.get("topic_channel", False),
           "url_trace": link["trace"], "owned": _owned(artist, title),
           "checked": dt.datetime.now().isoformat(timespec="seconds")}
    cache[key] = res
    _save("vet.json", cache)
    run.event("vet", artist=artist, title=title, verdict=verdict, mb_ok=mb_ok, url_source=link["url_source"])
    return res


# ----------------------------------------------------------------------------- tools: picks + feedback
def add_pick(artist: str, title: str, reason: str, sources: str = "") -> dict:
    """Record a recommendation. Refused unless vet_track did not reject it and the user does not already own
    it. 'reason' says why it fits; 'sources' lists the corpus URLs the reason rests on."""
    if _owned(artist, title):
        return {"status": "refused", "why": "already in the user's library"}
    v = vet_track(artist, title)
    if v.get("error"):
        return {"status": "refused", "why": v["error"]}
    if v["verdict"] == "rejected":
        return {"status": "refused", "why": "vet_track rejected it: no strict match found, it may not exist"}
    picks = _load("picks.json", {})
    pid = hashlib.sha1(f"{norm_key(artist)}|{norm_key(title)}".encode()).hexdigest()[:10]
    picks[pid] = {**picks.get(pid, {}), "id": pid, "artist": artist, "title": title, "reason": reason,
                  "sources": sources, "verdict": v["verdict"],
                  "video": v.get("video"), "url_source": v.get("url_source"),
                  "topic_channel": v.get("topic_channel", False),
                  "added": picks.get(pid, {}).get("added") or dt.datetime.now().isoformat(timespec="seconds"),
                  "run": _run().id, "status": picks.get(pid, {}).get("status", "new"),
                  "rating": picks.get(pid, {}).get("rating")}
    _save("picks.json", picks)
    _run().event("pick", id=pid, artist=artist, title=title, verdict=v["verdict"], reason=_cut(reason, 300))
    return {"status": "added", "id": pid, "verdict": v["verdict"], "video": v.get("video")}


def list_picks(status: str = "all", limit: int = 30) -> dict:
    """List recorded picks. status: all, new, liked, disliked, neutral."""
    picks = list(_load("picks.json", {}).values())
    if status != "all":
        picks = [p for p in picks if p.get("status") == status]
    picks.sort(key=lambda p: p.get("added", ""), reverse=True)
    return {"total": len(picks), "picks": [{k: p.get(k) for k in ("id", "artist", "title", "verdict", "status",
                                                                  "reason", "video", "url_source")} for p in picks[:limit]]}


def record_feedback(pick_id: str, rating: int, note: str = "") -> dict:
    """The user's rating of a pick: 1 = liked, 0 = neutral, -1 = disliked. Ratings re-weight future frontier
    results (liked artists rise, artists disliked twice stop appearing)."""
    if rating not in (-1, 0, 1):
        return {"error": "rating must be -1, 0 or 1"}
    picks = _load("picks.json", {})
    if pick_id not in picks:
        return {"error": f"no pick with id {pick_id}"}
    picks[pick_id].update(rating=rating, status={1: "liked", 0: "neutral", -1: "disliked"}[rating],
                          feedback_note=note, rated=dt.datetime.now().isoformat(timespec="seconds"))
    _save("picks.json", picks)
    with open(_Box.p("feedback.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": picks[pick_id]["rated"], "pick_id": pick_id, "rating": rating, "note": note,
                            "artist": picks[pick_id]["artist"], "title": picks[pick_id]["title"]}) + "\n")
    _run().event("feedback", pick_id=pick_id, rating=rating)
    return {"status": "recorded", "pick": pick_id, "rating": rating}


# ----------------------------------------------------------------------------- registry
TOOLS = [library_profile, library_search, corpus_search, artist_doc, frontier, fetch_artist,
         artist_singles, vet_track, add_pick, list_picks, record_feedback]
_PY2JSON = {str: "string", int: "integer", float: "number", bool: "boolean"}


def schemas():
    """Ollama / OpenAI-style function schemas generated from the signatures and docstrings above."""
    out = []
    for fn in TOOLS:
        props, req = {}, []
        for name, p in inspect.signature(fn).parameters.items():
            props[name] = {"type": _PY2JSON.get(p.annotation, "string")}
            if p.default is inspect.Parameter.empty:
                req.append(name)
            else:
                props[name]["description"] = f"default {p.default!r}"
        out.append({"type": "function", "function": {"name": fn.__name__, "description": " ".join(fn.__doc__.split()),
                                                      "parameters": {"type": "object", "properties": props, "required": req}}})
    return out


def call(name, args):
    """Run one tool by name with a dict of arguments; errors come back as {'error': ...}, never raised."""
    fn = {f.__name__: f for f in TOOLS}.get(name)
    if not fn:
        return {"error": f"unknown tool {name}"}
    try:
        sig = inspect.signature(fn)
        clean = {}
        for k, v in (args or {}).items():
            if k in sig.parameters:
                ann = sig.parameters[k].annotation
                clean[k] = ann(v) if ann in (int, float) and not isinstance(v, bool) else \
                    (str(v).lower() in ("1", "true", "yes") if ann is bool and not isinstance(v, bool) else v)
        res = fn(**clean)
    except Exception as e:                                      # report, don't crash the agent loop
        res = {"error": f"{type(e).__name__}: {e}"}
    _run().event("tool_call", tool=name, args=args, error=res.get("error") if isinstance(res, dict) else None)
    return res
