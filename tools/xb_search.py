"""
===============================================================================
   CROSSBONES · step 1b · xb_search.py
   -----------------------------------
   Turns library.json seeds into YouTube searches and records the results as
   CANDIDATE songs (metadata only). Nothing is downloaded.

   - Builds a ranked query plan: seed artists (weighted by how many of their
     tracks you own), then style descriptors ("Dark Outlaw Country", ...)
   - Skips queries already run in the last --repeat-days days
   - search.list (type=video, Music category) -> videos.list for duration/views
   - Filters out shorts, long mixes and live streams; marks songs you already own
   - Appends everything to crossbones_data/: candidates.json, queries.jsonl,
     candidates_review.csv (one row per NEW candidate, best first, for you to read)

   Quota: YouTube allows about 100 searches per day per project by default, so
   each run spends a budget (default 20) and the log refuses to pass --daily-cap.

   API key: put   YT_API_KEY=...   in a .env file next to this script (or set the
   environment variable). Never commit .env.

   Usage:
     py xb_search.py --plan                      # show the ranked query plan, spend nothing
     py xb_search.py                             # run 20 searches
     py xb_search.py --budget 50 --data crossbones_data
===============================================================================
"""

import argparse
import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from xb_library import parse_stem, norm_key, flags_for  # same name parser as the library

API = "https://www.googleapis.com/youtube/v3/"
MIN_S, MAX_S = 90, 12 * 60       # keep 1.5 to 12 minute videos: no shorts, no hour-long mixes


def load_key():
    key = os.environ.get("YT_API_KEY", "").strip()
    env = os.path.join(HERE, ".env")
    if not key and os.path.exists(env):
        for line in open(env, encoding="utf-8"):
            if line.strip().startswith("YT_API_KEY="):
                key = line.split("=", 1)[1].split(" #", 1)[0].strip().strip('"').strip("'")
    return key


def api_get(endpoint, params, key):
    url = API + endpoint + "?" + urllib.parse.urlencode({**params, "key": key})
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        reason = ""
        try:
            reason = json.loads(body)["error"]["errors"][0]["reason"]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} {reason or body[:200]}")


def iso_duration(s):
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return None
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def pt_today():
    """YouTube quota resets at midnight Pacific; approximate with UTC-8."""
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=8)).date().isoformat()


def read_jsonl(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(l) for l in f if l.strip()]


def build_plan(lib, artist_share=0.8):
    """Ranked queries: artists by owned-track count, descriptors by count; interleaved by share."""
    artists = [{"q": a["name"], "kind": "artist", "weight": a["tracks"]} for a in lib["seeds"]["artists"]]
    descs = [{"q": d["text"], "kind": "descriptor", "weight": d["count"]} for d in lib["seeds"]["descriptors"]]
    plan, ia, idd = [], 0, 0
    while ia < len(artists) or idd < len(descs):
        take_artist = idd >= len(descs) or (ia < len(artists) and (len(plan) + 1) * artist_share > ia)
        if take_artist:
            plan.append(artists[ia]); ia += 1
        else:
            plan.append(descs[idd]); idd += 1
    return plan


def main():
    ap = argparse.ArgumentParser(description="CROSSBONES: library seeds -> YouTube candidate songs")
    ap.add_argument("--data", default="crossbones_data", help="folder holding library.json (default ./crossbones_data)")
    ap.add_argument("--budget", type=int, default=20, help="searches to spend this run (default 20)")
    ap.add_argument("--daily-cap", type=int, default=95, help="stop before this many searches per Pacific day")
    ap.add_argument("--repeat-days", type=int, default=30, help="don't re-run a query within N days")
    ap.add_argument("--per-query", type=int, default=25, help="results per search, max 50 (default 25)")
    ap.add_argument("--plan", action="store_true", help="print the query plan and exit (spends nothing)")
    a = ap.parse_args()

    lib_path = os.path.join(a.data, "library.json")
    if not os.path.exists(lib_path):
        print(f"✖ {lib_path} not found. Run xb_library.py first."); return 1
    lib = json.load(open(lib_path, encoding="utf-8"))
    qlog_path = os.path.join(a.data, "queries.jsonl")
    cand_path = os.path.join(a.data, "candidates.json")
    qlog = read_jsonl(qlog_path)
    cands = json.load(open(cand_path, encoding="utf-8")) if os.path.exists(cand_path) else {}

    owned_titles = {norm_key(t["title"]) for t in lib["tracks"] if t["title"]}
    owned_pairs = {(norm_key(t["artist"]), norm_key(t["title"])) for t in lib["tracks"] if t["artist"] and t["title"]}
    cutoff = (dt.datetime.now() - dt.timedelta(days=a.repeat_days)).isoformat()
    recent = {q["q"].casefold() for q in qlog if q["at"] >= cutoff}
    plan = [p for p in build_plan(lib) if p["q"].casefold() not in recent]
    used_today = sum(1 for q in qlog if q.get("pt_day") == pt_today())
    room = max(0, min(a.budget, a.daily_cap - used_today))

    print("======================================================")
    print("   CROSSBONES · xb_search")
    print("======================================================")
    print(f"   Library    : {lib['counts']['files']} tracks · {len(lib['seeds']['artists'])} seed artists · "
          f"{len(lib['seeds']['descriptors'])} descriptors")
    print(f"   Candidates : {len(cands)} recorded so far")
    print(f"   Searches   : {used_today} used today (Pacific) · cap {a.daily_cap} · this run {room}")
    print(f"   Plan       : {len(plan)} queries not run in the last {a.repeat_days} days")
    print("======================================================")
    if a.plan:
        for i, p in enumerate(plan[:60], 1):
            print(f"  {i:3d}. [{p['kind']:<10}] w={p['weight']:<3} {p['q']}")
        if len(plan) > 60:
            print(f"  ... {len(plan) - 60} more")
        return 0
    key = load_key()
    if not key:
        print("✖ No API key. Put YT_API_KEY=... in .env next to this script."); return 1
    if room == 0:
        print("✖ Daily cap reached (or budget 0). Try again after midnight Pacific."); return 1

    batch, new_total, t0 = plan[:room], 0, time.time()
    for i, p in enumerate(batch, 1):
        print(f"\n[{i}/{len(batch)}] {p['kind']}: {p['q']}")
        entry = {"q": p["q"], "kind": p["kind"], "at": dt.datetime.now().isoformat(timespec="seconds"),
                 "pt_day": pt_today(), "results": 0, "kept": 0, "new": 0, "error": None}
        try:
            s = api_get("search", {"part": "snippet", "q": p["q"], "type": "video", "videoCategoryId": "10",
                                   "maxResults": min(50, a.per_query), "safeSearch": "none"}, key)
            ids = [it["id"]["videoId"] for it in s.get("items", []) if it.get("id", {}).get("videoId")]
            entry["results"] = len(ids)
            v = api_get("videos", {"part": "snippet,contentDetails,statistics", "id": ",".join(ids)}, key) if ids else {"items": []}
            for it in v.get("items", []):
                sn, cd, stt = it["snippet"], it["contentDetails"], it.get("statistics", {})
                dur = iso_duration(cd.get("duration"))
                if sn.get("liveBroadcastContent") != "none" or dur is None or not (MIN_S <= dur <= MAX_S):
                    continue
                entry["kept"] += 1
                pr = parse_stem(sn["title"])
                artist = pr["artist"] or re.sub(r"(?i)\s*-\s*topic$|vevo$", "", sn.get("channelTitle", "")).strip()
                owned = norm_key(pr["title"]) in owned_titles and (
                    not pr["artist"] or (norm_key(pr["artist"]), norm_key(pr["title"])) in owned_pairs)
                vid = it["id"]
                c = cands.get(vid)
                if c is None:
                    c = cands[vid] = {
                        "video_id": vid, "url": f"https://www.youtube.com/watch?v={vid}",
                        "yt_title": sn["title"], "channel": sn.get("channelTitle", ""),
                        "published": sn.get("publishedAt", "")[:10], "duration_s": dur,
                        "views": int(stt.get("viewCount", 0) or 0),
                        "artist": artist, "title": pr["title"], "artist_from": "title" if pr["artist"] else "channel",
                        "flags": flags_for(sn["title"], dur), "owned": owned,
                        "found_by": [], "first_seen": entry["at"], "status": "new",
                    }
                    if not owned:
                        entry["new"] += 1
                if p["q"] not in c["found_by"]:
                    c["found_by"].append(p["q"])
        except RuntimeError as e:
            entry["error"] = str(e)
            print(f"  ✖ {e}")
            if "quota" in str(e).lower():
                with open(qlog_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(entry) + "\n")
                print("  quota exhausted; stopping."); break
        new_total += entry["new"]
        print(f"  results {entry['results']} · kept {entry['kept']} (1.5-12 min) · new to you {entry['new']}"
              f"   [{i}/{len(batch)} · {time.time() - t0:4.0f}s]")
        with open(qlog_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
        with open(cand_path, "w", encoding="utf-8") as f:       # save after every query: safe to Ctrl+C
            json.dump(cands, f, ensure_ascii=False, indent=1)

    # review sheet: new, not owned, best first (found by more queries, then views)
    rows = sorted((c for c in cands.values() if not c["owned"] and c["status"] == "new"),
                  key=lambda c: (-len(c["found_by"]), -c["views"]))
    rev = os.path.join(a.data, "candidates_review.csv")
    with open(rev, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["video_id", "artist", "title", "channel", "duration", "views", "found_by", "flags", "url"])
        for c in rows:
            w.writerow([c["video_id"], c["artist"], c["title"], c["channel"],
                        f"{c['duration_s'] // 60}:{c['duration_s'] % 60:02d}", c["views"],
                        " ; ".join(c["found_by"]), " ".join(c["flags"]), c["url"]])
    print(f"\nDone. {new_total} new candidates this run · {len(cands)} recorded · "
          f"{len(rows)} in {rev}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
