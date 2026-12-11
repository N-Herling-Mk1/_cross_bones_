"""
===============================================================================
   CROSSBONES · step 2d · xb_queue.py  (picks -> queue.csv of YouTube links)
   ------------------------------------------------------------------------
   The hand-off list: one row per song to examine, with its YouTube watch URL
   and where that URL came from. Nothing is downloaded here.

   --fill finds links for picks that don't have one yet (xb_urls.py):
       1. MusicBrainz URL relationships on the matching recordings (no key)
       2. YouTube Data API search, strict match (free key; XB_MAX_YT per run)
   Links found are written back to picks.json and vet.json, so each pick is
   resolved once. --retry also re-tries picks where an earlier run found no
   link (for example after you add a YouTube key, or the next day's quota).

   Usage (from the tools folder):
     py xb_queue.py                      # write queue.csv from what's known, spend nothing
     py xb_queue.py --fill               # find missing links, then write queue.csv
     py xb_queue.py --fill --retry --max-yt 20
     py xb_queue.py --fill --no-youtube  # MusicBrainz only
     py xb_queue.py --candidates         # also list xb_search.py candidates (already have links)

   Output: <data>/queue.csv   columns: id, artist, title, verdict, status, rating,
           url, url_source, topic_channel, added
===============================================================================
"""

import argparse
import csv
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import xb_tools                                    # noqa: E402
import xb_urls                                     # noqa: E402
from xb_common import bar, env                     # noqa: E402

COLS = ["id", "artist", "title", "verdict", "status", "rating", "url", "url_source", "topic_channel", "added"]


def needs_link(p, retry):
    if p.get("video"):
        return False
    if p.get("verdict") == "rejected":
        return False
    return retry or "url_source" not in p          # never tried by the 0.3 resolver, or retry asked


def main():
    ap = argparse.ArgumentParser(description="CROSSBONES: write queue.csv of YouTube links for your picks")
    ap.add_argument("--data", default="crossbones_data")
    ap.add_argument("--fill", action="store_true", help="find links for picks that don't have one")
    ap.add_argument("--retry", action="store_true", help="with --fill: also retry picks where no link was found")
    ap.add_argument("--no-youtube", action="store_true", help="with --fill: MusicBrainz only, spend no quota")
    ap.add_argument("--max-yt", type=int, default=None, help="YouTube searches allowed this run (default XB_MAX_YT or 10)")
    ap.add_argument("--max-calls", type=int, default=500, help="live API calls allowed this run (default 500)")
    ap.add_argument("--status", default="all", help="only picks with this status: new, liked, neutral, disliked")
    ap.add_argument("--candidates", action="store_true", help="also list xb_search.py candidates you don't own")
    ap.add_argument("--out", default=None, help="output CSV (default <data>/queue.csv)")
    a = ap.parse_args()

    if not os.path.isdir(a.data):
        sys.exit(f"✖ No data folder '{a.data}'. Run from the tools folder, or pass --data.")
    if a.max_yt is not None:
        os.environ["XB_MAX_YT"] = str(a.max_yt)
    if a.no_youtube:
        os.environ["XB_VET_YOUTUBE"] = "0"
    out_path = a.out or os.path.join(a.data, "queue.csv")

    print("=" * 72)
    print("  CROSSBONES · xb_queue.py")
    print(f"   Data     : {os.path.abspath(a.data)}")
    print(f"   Output   : {os.path.abspath(out_path)}")
    yt = "off (--no-youtube)" if a.no_youtube else ("on, " + env("XB_MAX_YT", "10") + " searches max"
                                                     if env("YT_API_KEY") else "off (no YT_API_KEY in .env)")
    print(f"   Fill     : {'yes' if a.fill else 'no (add --fill to look up missing links)'}"
          + (f" · MusicBrainz on · YouTube {yt}" if a.fill else ""))
    print("=" * 72)

    run = xb_tools.init(a.data, "xb_queue", max_calls=a.max_calls)
    picks_path = os.path.join(a.data, "picks.json")
    picks = json.load(open(picks_path, encoding="utf-8")) if os.path.exists(picks_path) else {}
    print(f"  {len(picks)} picks in picks.json")

    # ---------------------------------------------------------------- fill missing links
    if a.fill:
        todo = [p for p in picks.values() if needs_link(p, a.retry)]
        print(f"  {len(todo)} need a link" + (" (including earlier misses)" if a.retry else ""))
        found = {"musicbrainz": 0, "youtube_api": 0, None: 0}
        t0 = time.time()
        stopped = None
        for i, p in enumerate(todo, 1):
            bar(i - 1, len(todo), t0, f"{p['artist']} - {p['title']}")
            if a.retry:                                           # forget the cached miss so vet_track looks again
                cache = xb_tools._load("vet.json", {})
                cache.pop(f"{xb_tools.norm_key(p['artist'])}|{xb_tools.norm_key(xb_tools._bare(p['title']))}", None)
                xb_tools._save("vet.json", cache)
            v = xb_tools.vet_track(p["artist"], p["title"])
            if v.get("error"):
                stopped = v["error"]
                break
            p.update(video=v.get("video"), url_source=v.get("url_source"),
                     topic_channel=v.get("topic_channel", False), verdict=v.get("verdict", p.get("verdict")))
            found[v.get("url_source")] = found.get(v.get("url_source"), 0) + 1
            xb_tools._save("picks.json", picks)                  # save as we go: an interrupted run keeps its work
        bar(len(todo) if not stopped else i - 1, len(todo), t0, "done" if not stopped else "stopped")
        print()
        if stopped:
            print(f"  ✖ Stopped early: {stopped}")
        print(f"  Links found: {found['musicbrainz']} from MusicBrainz, {found['youtube_api']} from the YouTube API, "
              f"{found[None]} still missing · YouTube searches used: {xb_urls.yt_used()}")

    # ---------------------------------------------------------------- write queue.csv
    rows = [p for p in picks.values() if a.status == "all" or p.get("status") == a.status]
    rows = [p for p in rows if p.get("verdict") != "rejected"]
    rows.sort(key=lambda p: (p.get("video") is None, p.get("added", "")))
    if a.candidates:
        cpath = os.path.join(a.data, "candidates.json")
        cands = json.load(open(cpath, encoding="utf-8")) if os.path.exists(cpath) else {}
        cands = cands.values() if isinstance(cands, dict) else cands
        seen = {p.get("video") for p in rows}
        for c in cands:
            if c.get("owned") or c.get("url") in seen:
                continue
            rows.append({"id": "yt:" + c["video_id"], "artist": c.get("artist", ""), "title": c.get("title", ""),
                         "verdict": "candidate", "status": c.get("status", "new"), "rating": None,
                         "url": c["url"], "url_source": "youtube_search",
                         "topic_channel": c.get("channel", "").lower().endswith("- topic"),
                         "added": c.get("first_seen", "")})
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8-sig") as f:    # utf-8-sig: Excel reads accents right
        w = csv.writer(f)
        w.writerow(COLS)
        for p in rows:
            w.writerow([p.get("id"), p.get("artist"), p.get("title"), p.get("verdict"), p.get("status"),
                        p.get("rating"), p.get("video") or p.get("url") or "", p.get("url_source") or "",
                        int(bool(p.get("topic_channel"))), p.get("added", "")])
    with_link = sum(1 for p in rows if p.get("video") or p.get("url"))
    print(f"  ✔ queue.csv: {len(rows)} rows, {with_link} with a link, {len(rows) - with_link} without")
    run.end(rows=len(rows), with_link=with_link, yt_used=xb_urls.yt_used())


if __name__ == "__main__":
    main()
