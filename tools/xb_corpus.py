"""
===============================================================================
   CROSSBONES · step 2a · xb_corpus.py
   -----------------------------------
   Builds a text + relation corpus for your seed artists from FREE, no-key sources:
     MusicBrainz  - artist identity, relations (members, collaborations), tags/genres
     Wikidata     - genres, "influenced by", record label, country
     Wikipedia    - the article summary (CC BY-SA text) for RAG retrieval

   Artist identity is pinned with one of YOUR song titles:
     artist:"Asia" AND recording:"Heat of the Moment"  -> the right Asia, in one call.
   Falls back to a plain artist-name search, flagged when ambiguous.

   Every API call and every match decision goes to <data>/log/events.jsonl.
   Every response is cached; re-runs only fetch what is new.

   Usage:
     py xb_corpus.py                       # all seed artists (MusicBrainz: ~1 req/s, so ~3 s/artist)
     py xb_corpus.py --limit 25            # first 25 seeds (most tracks first) - try this first
     py xb_corpus.py --refresh             # rebuild docs (cached responses still reused)

   Outputs in <data>/corpus/:
     artists/<mbid>.json   one document per matched artist (sources + retrieval times)
     index.json            seed name -> match result
     frontier.json         artists linked to your seeds but not in your library, ranked by
                           how many of your seeds link to them  (first recommendation signal)
     corpus_report.txt     unmatched / ambiguous seeds to check, top frontier
===============================================================================
"""

import argparse
import datetime as dt
import json
import os
import sys
import time
import urllib.parse
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from xb_common import Run, bar, user_agent               # noqa: E402
from xb_library import norm_key, COLLAB, squash          # noqa: E402

MB = "https://musicbrainz.org/ws/2/"
WD = "https://www.wikidata.org/w/api.php"
WP = "https://en.wikipedia.org/api/rest_v1/page/summary/"
WD_PROPS = {"P136": "genres", "P737": "influenced_by", "P264": "labels", "P495": "country"}
ARTIST_REL_KEEP = {"member of band", "collaboration", "supporting musician", "is person", "subgroup",
                   "founder", "tribute", "vocal supporting musician", "instrumental supporting musician"}


def lucene(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def titles_by_artist(lib):
    """norm artist -> library titles (high-confidence parses first), skipping excluded/covers."""
    out = defaultdict(list)
    rank = {"high": 0, "override": 0, "medium": 1, "low": 2}
    for t in sorted(lib["tracks"], key=lambda t: rank.get(t["parse"]["confidence"], 3)):
        if t["exclude"] or "cover" in t["flags"] or not t["title"]:
            continue
        for name in (squash(x) for x in COLLAB.split(t["artist"]) if squash(x)):
            out[norm_key(name)].append(t["title"])
    return out


def match_artist(run, name, titles):
    """Return (match dict | None, decision dict). Tries recording anchors, then artist search."""
    nk = norm_key(name)
    tried = []
    for title in titles[:2]:
        q = f"artist:{lucene(name)} AND recording:{lucene(title)}"
        body = run.get_json("musicbrainz", MB + "recording", {"query": q, "fmt": "json", "limit": 5})
        tried.append({"anchor": title, "ok": body is not None})
        for rec in (body or {}).get("recordings", []):
            if int(rec.get("score", 0)) < 85:
                continue
            tk, rk = norm_key(title), norm_key(rec.get("title", ""))
            if not (tk == rk or (tk and tk in rk) or (rk and rk in tk)):
                continue
            for credit in rec.get("artist-credit", []):
                a = credit.get("artist", {}) if isinstance(credit, dict) else {}
                ak = norm_key(a.get("name", ""))
                if a.get("id") and (ak == nk or ak.startswith(nk) or nk.startswith(ak)):
                    return ({"mbid": a["id"], "name": a["name"]},
                            {"method": "recording_anchor", "anchor": title, "score": int(rec["score"]),
                             "recording": rec.get("title"), "ambiguous": False, "tried": tried})
    body = run.get_json("musicbrainz", MB + "artist", {"query": f"artist:{lucene(name)}", "fmt": "json", "limit": 5})
    cands = [a for a in (body or {}).get("artists", []) if norm_key(a.get("name", "")) == nk and int(a.get("score", 0)) >= 90]
    alts = [{"mbid": a["id"], "name": a["name"], "score": int(a.get("score", 0)),
             "disambiguation": a.get("disambiguation", ""), "country": a.get("country", "")} for a in cands[:4]]
    if not cands:
        return None, {"method": "unmatched", "tried": tried, "alternatives": alts}
    best = max(cands, key=lambda a: int(a.get("score", 0)))
    return ({"mbid": best["id"], "name": best["name"]},
            {"method": "artist_search", "score": int(best.get("score", 0)), "ambiguous": len(cands) > 1,
             "alternatives": alts, "tried": tried})


def wd_labels(run, qids):
    labels = {}
    qids = list(dict.fromkeys(q for q in qids if q))
    for i in range(0, len(qids), 50):
        body = run.get_json("wikidata", WD, {"action": "wbgetentities", "ids": "|".join(qids[i:i + 50]),
                                             "props": "labels", "languages": "en", "format": "json"})
        for q, ent in ((body or {}).get("entities") or {}).items():
            labels[q] = ((ent.get("labels") or {}).get("en") or {}).get("value", q)
    return labels


def build_doc(run, seed, match, decision):
    mbid = match["mbid"]
    a = run.get_json("musicbrainz", MB + f"artist/{mbid}",
                     {"inc": "url-rels+artist-rels+tags+genres", "fmt": "json"}) or {}
    now = dt.datetime.now().isoformat(timespec="seconds")
    doc = {
        "mbid": mbid, "name": a.get("name", match["name"]), "seed_name": seed["name"], "library_tracks": seed["tracks"],
        "type": a.get("type"), "country": a.get("country"), "disambiguation": a.get("disambiguation", ""),
        "life_span": a.get("life-span", {}),
        "mb_genres": [g["name"] for g in sorted(a.get("genres", []), key=lambda g: -g.get("count", 0))],
        "mb_tags": [t["name"] for t in sorted(a.get("tags", []), key=lambda t: -t.get("count", 0))][:15],
        "related": [], "wikidata": None, "wikipedia": None,
        "match": decision, "sources": {"musicbrainz": {"url": f"https://musicbrainz.org/artist/{mbid}", "retrieved": now}},
    }
    qid = None
    for rel in a.get("relations", []):
        if rel.get("target-type") == "artist" and rel.get("type") in ARTIST_REL_KEEP and rel.get("artist"):
            doc["related"].append({"mbid": rel["artist"]["id"], "name": rel["artist"]["name"],
                                   "type": rel["type"], "direction": rel.get("direction")})
        if rel.get("type") == "wikidata" and rel.get("url", {}).get("resource"):
            qid = rel["url"]["resource"].rstrip("/").rsplit("/", 1)[-1]
    if qid:
        body = run.get_json("wikidata", WD, {"action": "wbgetentities", "ids": qid, "props": "claims|sitelinks",
                                             "format": "json"})
        ent = ((body or {}).get("entities") or {}).get(qid, {})
        claims, wd = ent.get("claims", {}), {"qid": qid}
        ids = {}
        for prop, field in WD_PROPS.items():
            ids[field] = [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims.get(prop, [])
                          if c.get("mainsnak", {}).get("datavalue", {}).get("value", {}).get("id")]
        labels = wd_labels(run, [q for v in ids.values() for q in v])
        for field, qs in ids.items():
            wd[field] = [{"qid": q, "label": labels.get(q, q)} for q in qs]
        doc["wikidata"] = wd
        doc["sources"]["wikidata"] = {"url": f"https://www.wikidata.org/wiki/{qid}", "retrieved": now}
        title = (ent.get("sitelinks", {}).get("enwiki") or {}).get("title")
        if title:
            s = run.get_json("wikipedia", WP + urllib.parse.quote(title.replace(" ", "_"), safe=""))
            if s and s.get("extract"):
                doc["wikipedia"] = {"title": title, "summary": s["extract"],
                                    "url": (s.get("content_urls", {}).get("desktop", {}) or {}).get("page"),
                                    "license": "CC BY-SA 4.0"}
                doc["sources"]["wikipedia"] = {"url": doc["wikipedia"]["url"], "retrieved": now}
    return doc


def main():
    ap = argparse.ArgumentParser(description="CROSSBONES: free-source corpus for your seed artists")
    ap.add_argument("--data", default="crossbones_data")
    ap.add_argument("--limit", type=int, default=0, help="only the first N seeds (most tracks first)")
    ap.add_argument("--refresh", action="store_true", help="rebuild existing artist docs (cache still used)")
    a = ap.parse_args()

    lib_path = os.path.join(a.data, "library.json")
    if not os.path.exists(lib_path):
        print(f"✖ {lib_path} not found. Run xb_library.py first."); return 1
    try:
        user_agent()
    except RuntimeError as e:
        print(f"✖ {e}"); return 1
    lib = json.load(open(lib_path, encoding="utf-8"))
    seeds = lib["seeds"]["artists"][: a.limit or None]
    run = Run(a.data, "xb_corpus")
    cdir = os.path.join(a.data, "corpus")
    os.makedirs(os.path.join(cdir, "artists"), exist_ok=True)
    idx_path = os.path.join(cdir, "index.json")
    index = json.load(open(idx_path, encoding="utf-8")) if os.path.exists(idx_path) else {}
    titles = titles_by_artist(lib)

    print("======================================================")
    print("   CROSSBONES · xb_corpus   (MusicBrainz · Wikidata · Wikipedia)")
    print("======================================================")
    print(f"   Run      : {run.id}")
    print(f"   Seeds    : {len(seeds)} of {len(lib['seeds']['artists'])}")
    print(f"   Already  : {sum(1 for s in seeds if s['name'] in index and index[s['name']].get('mbid'))} matched in index")
    print(f"   Log      : {run.log_path}")
    print("======================================================\n")

    t0, counts = time.time(), defaultdict(int)
    for i, seed in enumerate(seeds, 1):
        bar(i - 1, len(seeds), t0, seed["name"])
        prev = index.get(seed["name"])
        if prev and prev.get("mbid") and not a.refresh and \
                os.path.exists(os.path.join(cdir, "artists", prev["mbid"] + ".json")):
            counts["skipped"] += 1
            continue
        try:
            match, decision = match_artist(run, seed["name"], titles.get(norm_key(seed["name"]), []))
            run.event("match", seed=seed["name"], mbid=match and match["mbid"], **decision)
            if not match:
                index[seed["name"]] = {"mbid": None, "method": "unmatched", "alternatives": decision.get("alternatives", [])}
                counts["unmatched"] += 1
            else:
                doc = build_doc(run, seed, match, decision)
                with open(os.path.join(cdir, "artists", match["mbid"] + ".json"), "w", encoding="utf-8") as f:
                    json.dump(doc, f, ensure_ascii=False, indent=1)
                index[seed["name"]] = {"mbid": match["mbid"], "name": doc["name"], "method": decision["method"],
                                       "ambiguous": decision.get("ambiguous", False),
                                       "has_wikipedia": bool(doc["wikipedia"]), "has_wikidata": bool(doc["wikidata"])}
                counts[decision["method"]] += 1
                counts["ambiguous"] += decision.get("ambiguous", False)
        except Exception as e:                                   # keep going; the log has the details
            run.event("error", seed=seed["name"], error=f"{type(e).__name__}: {e}")
            counts["errors"] += 1
        with open(idx_path, "w", encoding="utf-8") as f:         # save every artist: safe to Ctrl+C
            json.dump(index, f, ensure_ascii=False, indent=1)
    bar(len(seeds), len(seeds), t0, "done")
    print("\n")

    # frontier: artists linked from your matched seeds, not themselves seeds
    seed_mbids = {v["mbid"] for v in index.values() if v.get("mbid")}
    seed_names = {norm_key(n) for n in index}
    front = defaultdict(lambda: {"name": None, "mbid": None, "qid": None, "linked_from": set(), "links": set()})
    for fn in os.listdir(os.path.join(cdir, "artists")):
        doc = json.load(open(os.path.join(cdir, "artists", fn), encoding="utf-8"))
        links = [(r["name"], r["mbid"], None, r["type"]) for r in doc["related"]]
        if doc.get("wikidata"):
            links += [(x["label"], None, x["qid"], "influenced by") for x in doc["wikidata"].get("influenced_by", [])]
        for name, mbid, qid, kind in links:
            if (mbid and mbid in seed_mbids) or norm_key(name) in seed_names:
                continue
            f_ = front[norm_key(name)]
            f_["name"] = f_["name"] or name; f_["mbid"] = f_["mbid"] or mbid; f_["qid"] = f_["qid"] or qid
            f_["linked_from"].add(doc["name"]); f_["links"].add(kind)
    frontier = sorted(({**v, "linked_from": sorted(v["linked_from"]), "links": sorted(v["links"]),
                        "seed_links": len(v["linked_from"])} for v in front.values()),
                      key=lambda v: (-v["seed_links"], v["name"] or ""))
    with open(os.path.join(cdir, "frontier.json"), "w", encoding="utf-8") as f:
        json.dump(frontier, f, ensure_ascii=False, indent=1)

    L = [f"CROSSBONES corpus report · run {run.id}", "",
         f"seeds processed: {len(seeds)} · {dict(counts)}",
         f"API calls: {run.stats['calls']} · cache hits: {run.stats['cache_hits']} · errors: {run.stats['errors']}", "",
         "UNMATCHED (check the library parse or add an override):"]
    L += [f"  {n}" for n, v in index.items() if not v.get("mbid")]
    L += ["", "AMBIGUOUS (matched by name only, several candidates - verify):"]
    L += [f"  {n} -> {v['name']}  https://musicbrainz.org/artist/{v['mbid']}" for n, v in index.items() if v.get("ambiguous")]
    L += ["", "TOP 40 FRONTIER (linked from the most of your artists, not in your library):"]
    L += [f"  {v['seed_links']:2d}  {v['name']:<32.32} via {', '.join(v['linked_from'][:4])}  [{', '.join(v['links'])}]"
          for v in frontier[:40]]
    with open(os.path.join(cdir, "corpus_report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    run.end(**{k: int(v) for k, v in counts.items()}, frontier=len(frontier))
    print("\n".join(L[:4]))
    print(f"\nDone. Read {os.path.join(cdir, 'corpus_report.txt')}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
