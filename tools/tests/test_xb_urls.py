"""
###############################################################################
#  !!! SYNTHETIC TEST FIXTURES — NOT REAL DATA !!!
#  Every artist, title, MBID and video ID below is MADE UP for this test.
#  No network: Run.get_json is replaced by a stub that returns hand-written
#  replies shaped like the MusicBrainz / YouTube Data API JSON.
#  Nothing here may be copied into crossbones_data or used as results.
###############################################################################
Run from the tools folder:   py tests\\test_xb_urls.py
"""
import json, os, shutil, sys, tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import xb_common, xb_tools, xb_urls, xb_queue   # noqa: E401

SYN = "SYNTHETIC"
VID_MB, VID_TOPIC, VID_FAN = "SYNmbVid001", "SYNtopic002", "SYNfanUp003"   # 11-char fake IDs

def rec(mbid, title, artist, score=100):
    return {"id": mbid, "title": title, "score": score, "first-release-date": "2001",
            "artist-credit": [{"name": artist, "artist": {"id": "syn-artist-" + artist, "name": artist}}]}

MB_SEARCH = {
    "Synth Alpha": {"recordings": [rec("syn-rec-a1", "Glass Road", "Synth Alpha"),
                                   rec("syn-rec-a2", "Glass Road (Live)", "Synth Alpha")]},
    "Synth Beta":  {"recordings": [rec("syn-rec-b1", "Iron Field", "Synth Beta")]},
    "Synth Gamma": {"recordings": []},
    "Synth Delta": {"recordings": [rec("syn-rec-d1", "Other Song", "Synth Delta")]},
}
MB_LOOKUP = {
    "syn-rec-a1": {"relations": [
        {"target-type": "url", "type": "free streaming", "ended": True,
         "url": {"resource": "https://www.youtube.com/watch?v=SYNended000"}},
        {"target-type": "url", "type": "free streaming", "ended": False,
         "url": {"resource": f"https://youtu.be/{VID_MB}"}}]},
    "syn-rec-b1": {"relations": [
        {"target-type": "url", "type": "streaming", "url": {"resource": "https://www.youtube.com/channel/UCsynthetic"}}]},
}
YT_SEARCH = {
    "Synth Beta Iron Field": {"items": [
        {"id": {"videoId": VID_FAN}, "snippet": {"title": "Synth Beta - Iron Field (fan upload)", "channelTitle": "random fan"}},
        {"id": {"videoId": VID_TOPIC}, "snippet": {"title": "Iron Field", "channelTitle": "Synth Beta - Topic"}}]},
    "Synth Gamma Made Up Song": {"items": [
        {"id": {"videoId": "SYNwrong004"}, "snippet": {"title": "Synth Gamma - Real Hit", "channelTitle": "Synth Gamma"}}]},
}
CALLS = []

def fake_get_json(self, source, url, params=None, **kw):
    params = params or {}
    CALLS.append((source, url.rsplit("/", 1)[-1] or url))
    self.stats["calls"] += 1
    if source == "musicbrainz" and url.endswith("/recording"):
        q = params["query"]
        for artist, body in MB_SEARCH.items():
            if f'artist:"{artist}"' in q:
                return body
        return {"recordings": []}
    if source == "musicbrainz" and "/recording/" in url:
        return MB_LOOKUP.get(url.rsplit("/", 1)[-1], {"relations": []})
    if source == "youtube":
        return YT_SEARCH.get(params["q"], {"items": []})
    raise AssertionError(f"unexpected call {source} {url}")

def check(cond, msg):
    print(("  PASS " if cond else "  FAIL ") + msg)
    if not cond:
        check.failed += 1
check.failed = 0

def main():
    print("=" * 72 + f"\n  xb_urls / xb_queue tests on {SYN} fixtures (no network)\n" + "=" * 72)
    xb_common.Run.get_json = fake_get_json
    os.environ.update(XB_CONTACT="synthetic-test", YT_API_KEY="SYNTHETIC-NOT-A-KEY", XB_VET_YOUTUBE="1", XB_MAX_YT="5")
    tmp = tempfile.mkdtemp(prefix="xb_syn_")
    try:
        json.dump({"_note": "SYNTHETIC library for tests", "tracks": [{"artist": "Synth Owned", "title": "Mine"}]},
                  open(os.path.join(tmp, "library.json"), "w"))
        xb_tools.init(tmp, "test")

        # unit: video_id parsing
        check(xb_urls.video_id("https://youtu.be/SYNmbVid001") == "SYNmbVid001", "youtu.be link")
        check(xb_urls.video_id("https://music.youtube.com/watch?v=SYNmbVid001&list=x") == "SYNmbVid001", "music.youtube link")
        check(xb_urls.video_id("https://www.youtube.com/channel/UCsynthetic") is None, "channel link is not a song")
        check(xb_urls.video_id("https://example.com/watch?v=SYNmbVid001") is None, "non-YouTube host ignored")

        # 1. MusicBrainz link wins; ended link skipped; no YouTube quota spent
        CALLS.clear()
        v = xb_tools.vet_track("Synth Alpha", "Glass Road")
        check(v["verdict"] == "confirmed" and v["url_source"] == "musicbrainz", "MB link used (confirmed)")
        check(v["video_id"] == VID_MB, "ended MB link skipped, live one kept")
        check(not any(s == "youtube" for s, _ in CALLS) and xb_urls.yt_used() == 0, "no YouTube search spent")

        # 2. MB confirms, only a channel link -> YouTube fallback prefers Topic channel over fan upload
        v = xb_tools.vet_track("Synth Beta", "Iron Field")
        check(v["verdict"] == "confirmed" and v["url_source"] == "youtube_api", "fallback to YouTube API")
        check(v["video_id"] == VID_TOPIC and v["topic_channel"], "Topic channel ranked above fan upload")

        # 3. invented song: MB has nothing, YouTube top result is a different song -> rejected, no link
        v = xb_tools.vet_track("Synth Gamma", "Made Up Song")
        check(v["verdict"] == "rejected" and v["video"] is None, "invented song rejected despite YouTube results")
        r = xb_tools.add_pick("Synth Gamma", "Made Up Song", "test")
        check(r["status"] == "refused", "add_pick refuses rejected song")

        # 4. add_pick stores the link; owned songs refused
        r = xb_tools.add_pick("Synth Alpha", "Glass Road", "SYNTHETIC test reason")
        check(r["status"] == "added" and r["video"].endswith(VID_MB), "add_pick stores the video URL")
        check(xb_tools.add_pick("Synth Owned", "Mine", "x")["status"] == "refused", "owned song refused")

        # 5. cache: second vet costs no calls
        n = len(CALLS); xb_tools.vet_track("Synth Alpha", "Glass Road")
        check(len(CALLS) == n, "vet.json cache hit, no calls")

        # 6. budget: XB_MAX_YT=1 -> second fallback search is refused, not spent
        xb_urls.reset(); os.environ["XB_MAX_YT"] = "1"
        hit, note = xb_urls.from_youtube(xb_tools._run(), "Synth Beta", "Iron Field", xb_tools.norm_key, xb_tools._bare)
        hit2, note2 = xb_urls.from_youtube(xb_tools._run(), "Synth Beta", "Iron Field", xb_tools.norm_key, xb_tools._bare)
        check(hit and hit2 is None and "budget" in note2 and xb_urls.yt_used() == 1, "XB_MAX_YT cap holds")
        os.environ["XB_MAX_YT"] = "5"

        # 7. xb_queue: an old-format pick (no url_source) gets filled; CSV written, one row per pick
        picks = json.load(open(os.path.join(tmp, "picks.json")))
        picks["oldpick001"] = {"id": "oldpick001", "artist": "Synth Beta", "title": "Iron Field", "verdict": "confirmed",
                               "video": None, "status": "new", "added": "2026-12-01T00:00:00", "_note": SYN}
        json.dump(picks, open(os.path.join(tmp, "picks.json"), "w"))
        cache = json.load(open(os.path.join(tmp, "vet.json")))
        cache.pop("synthbeta|ironfield", None); json.dump(cache, open(os.path.join(tmp, "vet.json"), "w"))
        sys.argv = ["xb_queue.py", "--data", tmp, "--fill"]
        xb_queue.main()
        picks = json.load(open(os.path.join(tmp, "picks.json")))
        check(picks["oldpick001"]["video"].endswith(VID_TOPIC), "xb_queue --fill back-filled the old pick")
        lines = open(os.path.join(tmp, "queue.csv"), encoding="utf-8-sig").read().strip().splitlines()
        check(lines[0].startswith("id,artist,title") and len(lines) == 3, f"queue.csv has header + 2 rows ({len(lines)-1})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print("=" * 72 + f"\n  {'ALL PASS' if not check.failed else str(check.failed) + ' FAILED'}  ({SYN} fixtures)\n" + "=" * 72)
    sys.exit(1 if check.failed else 0)

if __name__ == "__main__":
    main()
