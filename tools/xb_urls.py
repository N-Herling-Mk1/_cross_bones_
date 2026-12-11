"""
===============================================================================
   CROSSBONES · xb_urls.py  (artist + title -> one YouTube watch URL)
   ------------------------------------------------------------------
   The end point of the find step: a link to the song that will be examined.
   Two sources, tried in order, both free and both within their terms:

     1. MusicBrainz URL relationships
        recording search (strict artist + title match)  ->  for the best few
        matching recordings: /recording/<mbid>?inc=url-rels  ->  any YouTube
        link that editors attached to that recording ("free streaming" etc.).
        No key. 1 request/s (xb_common throttles). Coverage is partial: many
        recordings have no YouTube link yet.

     2. YouTube Data API (fallback, only if YT_API_KEY is set)
        search.list, Music category, strict artist + title match on the
        result title / channel. Ranked: "Artist - Topic" channel (official
        audio) > the artist's own channel > any strict match. Costs 100 quota
        units per search (about 100 searches/day on a free key), capped per
        session by XB_MAX_YT.

   Nothing here reads YouTube web pages or downloads anything.

   Every answer records where the link came from (url_source) and what was
   tried, so a bad link can be traced. Results are cached by xb_common (API
   responses) and by the callers (vet.json, picks.json).
===============================================================================
"""

import re

from xb_common import env

MB = "https://musicbrainz.org/ws/2/"
YT = "https://www.googleapis.com/youtube/v3/"

_VID = re.compile(r"(?:[?&]v=|youtu\.be/|/embed/|/shorts/|/v/|/live/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")
_YT_HOST = re.compile(r"^https?://(?:www\.|m\.|music\.)?(?:youtube\.com|youtu\.be)/", re.I)


class _State:
    yt_used = 0


def reset():
    """Start a new session: the YouTube search counter goes back to 0."""
    _State.yt_used = 0


def yt_used():
    return _State.yt_used


def video_id(url):
    """11-character video ID from any YouTube watch / short / embed / youtu.be URL, else None.
    Channel and playlist URLs return None (they don't point at one song)."""
    if not url or not _YT_HOST.match(url):
        return None
    m = _VID.search(url)
    return m.group(1) if m else None


def watch_url(vid):
    return f"https://www.youtube.com/watch?v={vid}"


def _lucene(s):
    return '"' + re.sub(r'([\\"])', r"\\\1", s) + '"'


# ----------------------------------------------------------------------------- MusicBrainz
def mb_matches(run, artist, title, norm_key, bare, limit=5):
    """Recordings from a MusicBrainz search that strictly match (artist, title): score >= 90, same
    normalized title (bracketed parts ignored), artist credit matches. Best first."""
    q = f"recording:{_lucene(title)} AND artist:{_lucene(artist)}"
    body = run.get_json("musicbrainz", MB + "recording", {"query": q, "fmt": "json", "limit": limit})
    ak, tk = norm_key(artist), norm_key(bare(title))
    out = []
    for rec in (body or {}).get("recordings", []):
        if int(rec.get("score", 0)) < 90 or norm_key(bare(rec.get("title", ""))) != tk:
            continue
        for c in rec.get("artist-credit", []):
            a = c.get("artist", {}) if isinstance(c, dict) else {}
            if ak and (ak == norm_key(a.get("name", "")) or ak in norm_key(c.get("name", "") or "")):
                out.append({"recording_mbid": rec["id"], "artist_mbid": a.get("id"),
                            "first_release": rec.get("first-release-date", ""), "score": int(rec["score"])})
                break
    return out


def mb_youtube_links(run, recording_mbid):
    """YouTube video links attached to one recording in MusicBrainz (ended links skipped)."""
    body = run.get_json("musicbrainz", MB + "recording/" + recording_mbid, {"inc": "url-rels", "fmt": "json"})
    links = []
    for rel in (body or {}).get("relations", []):
        if rel.get("target-type") != "url" or rel.get("ended"):
            continue
        res = (rel.get("url") or {}).get("resource", "")
        vid = video_id(res)
        if vid:
            links.append({"video_id": vid, "url": watch_url(vid), "rel_type": rel.get("type", ""), "raw": res})
    return links


def from_musicbrainz(run, matches, max_lookups=None):
    """First YouTube link found on the matching recordings, checking at most max_lookups of them."""
    n = int(max_lookups if max_lookups is not None else env("XB_MB_URL_LOOKUPS", "3"))
    tried = []
    for m in matches[:n]:
        links = mb_youtube_links(run, m["recording_mbid"])
        tried.append(m["recording_mbid"])
        if links:
            return {**links[0], "recording_mbid": m["recording_mbid"], "source": "musicbrainz"}, tried
    return None, tried


# ----------------------------------------------------------------------------- YouTube Data API
def youtube_enabled():
    return bool(env("YT_API_KEY")) and env("XB_VET_YOUTUBE", "1") != "0"


def from_youtube(run, artist, title, norm_key, bare):
    """Strict-match YouTube search. Returns (hit or None, note). Spends one search (100 units)."""
    key = env("YT_API_KEY")
    if not key or env("XB_VET_YOUTUBE", "1") == "0":
        return None, "no key" if not key else "disabled (XB_VET_YOUTUBE=0)"
    cap = int(env("XB_MAX_YT", "10"))
    if _State.yt_used >= cap:
        return None, f"YouTube search budget used up this session ({cap})"
    _State.yt_used += 1
    body = run.get_json("youtube", YT + "search", {"part": "snippet", "q": f"{artist} {title}", "type": "video",
                                                   "videoCategoryId": "10", "maxResults": 5, "key": key})
    if body is None:
        return None, "YouTube request failed (see log)"
    ak, tk = norm_key(artist), norm_key(bare(title))
    hits = []
    for rank, it in enumerate(body.get("items", [])):
        vid = (it.get("id") or {}).get("videoId")
        sn = it.get("snippet", {})
        yt_title, chan = norm_key(sn.get("title", "")), norm_key(sn.get("channelTitle", ""))
        if not (vid and tk and tk in yt_title and (ak in yt_title or chan.startswith(ak))):
            continue
        topic = chan.endswith("topic") and chan.startswith(ak)
        own = chan.startswith(ak)
        hits.append((0 if topic else 1 if own else 2, rank,
                     {"video_id": vid, "url": watch_url(vid), "channel": sn.get("channelTitle", ""),
                      "topic_channel": chan.endswith("topic"), "source": "youtube_api"}))
    if not hits:
        return None, "no strict match"
    hits.sort(key=lambda h: (h[0], h[1]))
    return hits[0][2], "ok"


# ----------------------------------------------------------------------------- both, in order
def resolve(run, artist, title, norm_key, bare, matches=None, use_youtube=True):
    """artist + title -> {"url", "video_id", "url_source", ...} or url None, with a trace of what was tried.
    matches: MusicBrainz strict matches if the caller already searched (saves a call)."""
    trace = {}
    if matches is None:
        matches = mb_matches(run, artist, title, norm_key, bare)
    trace["mb_matches"] = len(matches)
    hit, tried = from_musicbrainz(run, matches) if matches else (None, [])
    trace["mb_lookups"] = tried
    if hit is None and use_youtube:
        hit, note = from_youtube(run, artist, title, norm_key, bare)
        trace["youtube"] = note
    elif hit is None:
        trace["youtube"] = "not tried"
    res = {"url": None, "video_id": None, "url_source": None, "trace": trace}
    if hit:
        res.update({"url": hit["url"], "video_id": hit["video_id"], "url_source": hit["source"],
                    "channel": hit.get("channel", ""), "topic_channel": hit.get("topic_channel", False),
                    "recording_mbid": hit.get("recording_mbid", matches[0]["recording_mbid"] if matches else None)})
    run.event("url_resolve", artist=artist, title=title, url=res["url"], source=res["url_source"], **trace)
    return res
