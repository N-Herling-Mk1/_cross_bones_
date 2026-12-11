"""
===============================================================================
   CROSSBONES · step 1a · xb_library.py
   ------------------------------------
   Builds library.json: a catalogue of YOUR music folder, the seed source for
   the CROSSBONES search step. Runs locally; nothing touches the network.

   Per file it records: size, duration (WAV header, else ffprobe), artist, title,
   featured artists, descriptors (｜ style segments), flags (cover / live / remaster /
   lyric video / long-form ...), how the name was parsed, and a confidence level.

   Usage (from anywhere):
     py xb_library.py "C:\\...\\downloads_wav"                 # tags via ffprobe if on PATH
     py xb_library.py "C:\\...\\downloads_wav" --no-tags       # filenames only (fast)
     py xb_library.py "C:\\...\\downloads_wav" --out crossbones_data

   Outputs (in --out, default ./crossbones_data):
     library.json            the catalogue (schema "crossbones.library/1")
     library_report.txt      counts, low-confidence parses, long-form files, duplicates
     library_overrides.json  created empty on first run. Hand-fix any track by id:
                               { "<id>": {"artist": "...", "title": "...", "exclude": true} }
                             Re-run the script and overrides are applied last.
===============================================================================
"""

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import wave
from collections import Counter, defaultdict

SCHEMA = "crossbones.library/1"
EXTS = {".wav", ".mp3", ".flac", ".m4a", ".ogg", ".opus", ".aac", ".wma", ".mp4", ".webm", ".mkv"}
LONG_FORM_S = 15 * 60          # longer than this: compilation / ambience, not a seed track

# yt-dlp swaps characters Windows forbids for look-alikes; map them back.
LOOKALIKE = str.maketrans({
    "⧸": "/", "：": ":", "？": "?", "＂": '"', "｜": "|", "＊": "*", "＜": "<", "＞": ">", "＼": "\\",
    "‘": "'", "’": "'", "“": '"', "”": '"', "•": "|",
})
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D\U0001F1E6-\U0001F1FF]")
DASH_SEP = re.compile(r"\s+-\s+|\s*[–—]\s+|\s+[–—]\s*")
FEAT = re.compile(r"\b(?:feat\.?|ft\.?|featuring)\s+(.+)$", re.IGNORECASE)
COLLAB = re.compile(r"\s+(?:x|×)\s+", re.IGNORECASE)

# A bracket group containing any of these is clutter: dropped, but noted in flags.
CLUTTER_KW = re.compile(
    r"\b(official|video|audio|visuali[sz]er|lyrics?|letra|sub\.?|hd|hq|4k|1080p|720p|upgrade|"
    r"remaster(ed)?|version|edit|mix|demo|live|promo|explicit|clean|closed-captioned|captioned|"
    r"animated|montage|vod|pcm|stereo|mono|single|album|studio|extended|without intro|"
    r"m/?v|mv|anniversary|film restored|restored|archive|vinyl|toppop|vevo|dscvr)\b", re.IGNORECASE)
TRAIL_CLUTTER = re.compile(
    r"(?:\s+(?:official|oficial|video|music|audio|hd|hq|4k|remaster(?:ed)?|montage|version|lyrics?|"
    r"m/?v|mv|\d{4}))+\s*$", re.IGNORECASE)
GENRE_WORDS = re.compile(
    r"\b(country|metal|rock|anthem|gothic|industrial|darkwave|coldwave|wave|blues|gospel|outlaw|"
    r"nu metal|punk|pop|epic|music|riffs|viking|revival|duets|occult|swamp|ndh|soundtrack)\b", re.IGNORECASE)
FLAG_RULES = [   # (flag, pattern searched in the raw name)
    ("cover", re.compile(r"\bcover\b", re.I)),
    ("live", re.compile(r"\blive\b|live lounge|musikladen|toppop|top of the pops", re.I)),
    ("remaster", re.compile(r"remaster", re.I)),
    ("lyric_video", re.compile(r"\blyrics?\b|\bletra\b", re.I)),
    ("demo", re.compile(r"\bdemo\b", re.I)),
    ("alt_version", re.compile(r"\b(alt\.?|alternative|extended|club mix|remix|single edit|edit version|version ii)\b", re.I)),
    ("slowed", re.compile(r"\bslowed\b", re.I)),
    ("soundtrack", re.compile(r"grand theft auto|gtavi|gta vi|soundtrack|casino royale|spider-verse|angry birds", re.I)),
]


def bar(i, n, t0, width=30):
    frac = i / n if n else 1.0
    el = max(time.time() - t0, 1e-9)
    eta = el / i * (n - i) if i else 0
    sys.stdout.write(f"\r  [{'#' * int(width * frac)}{'.' * (width - int(width * frac))}] "
                     f"{i}/{n} {frac:5.1%}  {i / el:6.1f} files/s  ETA {eta:4.0f}s")
    sys.stdout.flush()


def squash(s):
    return re.sub(r"\s+", " ", s).strip(" -–—.,|/")


def norm_key(s):
    s = unicodedata.normalize("NFKD", s.casefold())
    return re.sub(r"[^0-9a-z]+", "", "".join(c for c in s if not unicodedata.combining(c)))


# ----------------------------------------------------------------------------- audio facts
def wav_duration(path, nbytes):
    try:
        with wave.open(path, "rb") as w:
            rate, ch, sw = w.getframerate(), w.getnchannels(), w.getsampwidth()
        return round((nbytes - 44) / (rate * ch * sw), 1) if rate and ch and sw else None
    except Exception:
        return None


def ffprobe(path):
    """(tags dict, duration seconds) from ffprobe; ({}, None) on any failure."""
    try:
        r = subprocess.run(["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", path],
                           capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        fmt = json.loads(r.stdout or "{}").get("format", {})
        tags = {k.lower(): str(v).strip() for k, v in (fmt.get("tags") or {}).items()}
        dur = float(fmt["duration"]) if fmt.get("duration") else None
        return tags, dur
    except Exception:
        return {}, None


def clean_tag_artist(a):
    a = squash(EMOJI.sub("", a.translate(LOOKALIKE)))
    a = re.sub(r"\s*-\s*topic$", "", a, flags=re.I)
    a = re.sub(r"(?i)\s*(official|vevo|music|channel)$", "", a)
    return squash(a)


# ----------------------------------------------------------------------------- name parsing
def split_brackets(text):
    """Remove clutter bracket groups. Returns (text, removed_groups, featured)."""
    removed, featured = [], []
    def repl(m):
        inner = m.group(0)[1:-1].strip()
        f = FEAT.search(inner) or re.match(r"(?i)^with\s+(.+)$", inner)
        if f:
            featured.extend(split_names(f.group(1))); removed.append(inner); return " "
        if CLUTTER_KW.search(inner) or re.search(r"(?i)\bfrom\b.*\b(album|gta|soundtrack)|\bcover\b|^\d{4}$", inner):
            removed.append(inner); return " "
        return m.group(0)
    prev = None
    while prev != text:   # nested/adjacent groups
        prev = text
        text = re.sub(r"\([^()]*\)|\[[^\[\]]*\]", repl, text)
    return squash(text), removed, featured


def split_names(s):
    s = re.sub(r"(?i)\band\b", "&", s)
    return [squash(p) for p in re.split(r",|&", s) if squash(p)]


def parse_stem(stem):
    """Filename stem -> dict(artist, title, featured, descriptors, removed, method, confidence)."""
    s = EMOJI.sub(" ", stem.translate(LOOKALIKE))
    s = re.sub(r"#\w+", " ", s)                       # hashtags
    s = re.sub(r"^\s*\d{1,3}\.\s+", "", s)            # "10. Electric Six - ..."
    s = re.sub(r"(?<=\S)\s{3,}(?=\S)", " - ", s)       # "Herb Alpert & the Tijuana Brass   A Taste of Honey"
    segs = [squash(p) for p in s.split("|") if squash(p)]
    main, descriptors, notes = (segs[0] if segs else s), [], []
    method = "dash"
    rest = segs[1:]
    if (rest and len(rest) == 1 and not DASH_SEP.search(main) and not GENRE_WORDS.search(rest[0])
            and len(main.split()) <= 4 and len(rest[0].split()) <= 5):
        main = f"{main} - {rest[0]}"; rest = []; method = "pipe"     # "Jay Ferguson | Thunder Island"
    for r in rest:                                    # style words -> descriptors (search seeds); the rest -> notes
        r = squash(TRAIL_CLUTTER.sub("", split_brackets(r.replace('"', " "))[0]))
        if r and not CLUTTER_KW.fullmatch(r):
            (descriptors if GENRE_WORDS.search(r) and not re.search(r"(?i)\b(album|vevo|dvd|vol\.?)\b", r) else notes).append(r)

    main, removed, featured = split_brackets(main)
    q = re.match(r'^\s*([^"]+?)\s+"([^"]+)"\s*$', main)  # DEVO "Whip It"
    if q and not DASH_SEP.search(main):
        main = f"{q.group(1)} - {q.group(2)}"; method = "quoted"
    main = squash(main.replace('"', " "))
    main = re.sub(r"(?i)\s+in the live lounge\b", "", main)
    parts = [squash(TRAIL_CLUTTER.sub("", p)) for p in DASH_SEP.split(main)]
    parts = [p for p in parts if p and not CLUTTER_KW.fullmatch(p)
             and not re.fullmatch(r"(?i)(official\s*)?(hd\s*)?(music\s*)?(video|audio)?(\s*montage)?(\s*version)?", p)]
    if len(parts) == 1 and ":" in parts[0]:          # "Panic! At The Disco: Emperor's New Clothes"
        left, right = parts[0].split(":", 1)
        if 0 < len(left.split()) <= 5 and right.strip():
            parts, method = [squash(left), squash(right)], "colon"

    if len(parts) > 2:                                # "Can You feel It - Nu Metal - isokuici"
        genre_parts = [p for p in parts if GENRE_WORDS.search(p) and len(p.split()) <= 3]
        if genre_parts and len(parts) - len(genre_parts) >= 2:
            descriptors += genre_parts
            parts = [p for p in parts if p not in genre_parts]
    if len(parts) >= 2:
        artist, title = parts[0], " - ".join(parts[1:])
        conf = "high" if len(parts) == 2 else "low"
    else:
        artist, title, method, conf = "", parts[0] if parts else squash(main), "title_only", "low"

    m = FEAT.search(title)
    if m: featured += split_names(m.group(1)); title = squash(title[:m.start()])
    m = FEAT.search(artist)
    if m: featured += split_names(m.group(1)); artist = squash(artist[:m.start()])
    title = squash(TRAIL_CLUTTER.sub("", title))
    return {"artist": artist, "title": title, "featured": featured, "descriptors": descriptors,
            "notes": notes, "removed": removed, "method": method, "confidence": conf}


def flags_for(stem, dur):
    f = sorted({name for name, pat in FLAG_RULES if pat.search(stem.translate(LOOKALIKE))})
    if dur and dur > LONG_FORM_S:
        f.append("long_form")
    return f


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="CROSSBONES: catalogue a local music folder into library.json")
    ap.add_argument("library", help="music folder (searched recursively)")
    ap.add_argument("--out", default="crossbones_data", help="output folder (default ./crossbones_data)")
    ap.add_argument("--no-tags", action="store_true", help="skip ffprobe tag reading (filenames only)")
    a = ap.parse_args()

    root = os.path.abspath(a.library)
    use_ff = not a.no_tags and shutil.which("ffprobe") is not None
    print("======================================================")
    print("   CROSSBONES · xb_library")
    print("======================================================")
    print(f"   Library : {root}")
    print(f"   Output  : {os.path.abspath(a.out)}")
    print(f"   Tags    : {'ffprobe' if use_ff else 'off' + ('' if a.no_tags else ' (ffprobe not on PATH)')}")
    print("======================================================")
    if not os.path.isdir(root):
        print(f"\n✖ Folder not found: {root}\n"); return 1

    print("\n[1/5] scanning ...")
    files = sorted(os.path.join(dp, f) for dp, _, fs in os.walk(root) for f in fs
                   if os.path.splitext(f)[1].lower() in EXTS)
    print(f"  {len(files)} audio/video file(s)")
    if not files:
        return 1

    print("\n[2/5] reading files" + (" + tags" if use_ff else "") + " ...")
    tracks, t0 = [], time.time()
    for i, p in enumerate(files, 1):
        rel = os.path.relpath(p, root)
        st = os.stat(p)
        stem, ext = os.path.splitext(os.path.basename(p))
        dur = wav_duration(p, st.st_size) if ext.lower() == ".wav" else None
        tags = {}
        if use_ff:
            tags, ffdur = ffprobe(p)
            dur = dur or (round(ffdur, 1) if ffdur else None)
        pr = parse_stem(stem)
        tracks.append({
            "id": hashlib.sha1(rel.casefold().encode("utf-8")).hexdigest()[:12],
            "file": rel, "ext": ext.lower().lstrip("."), "bytes": st.st_size,
            "modified": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
            "duration_s": dur,
            "artist": pr["artist"], "title": pr["title"], "featured": pr["featured"],
            "descriptors": pr["descriptors"], "notes": pr["notes"], "flags": flags_for(stem, dur),
            "parse": {"method": pr["method"], "confidence": pr["confidence"], "artist_source": "filename" if pr["artist"] else None,
                      "removed": pr["removed"]},
            "tags": {k: tags[k] for k in ("artist", "album_artist", "title", "album", "date", "genre") if tags.get(k)},
            "dup_group": None, "exclude": False,
        })
        if i % 20 == 0 or i == len(files):
            bar(i, len(files), t0)
    print()

    print("\n[3/5] resolving artists (orientation, tags) ...")
    left = Counter(norm_key(t["artist"]) for t in tracks if t["parse"]["method"] != "title_only" and t["artist"])
    right_titles = defaultdict(set)
    for t in tracks:
        if t["artist"] and t["title"] and t["parse"]["method"] != "title_only":
            bare = squash(re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", t["title"]))
            right_titles[norm_key(bare)].add(norm_key(t["artist"]))
    swapped = from_tag = 0
    for t in tracks:
        pa, tg = t["parse"], t["tags"]
        tag_artist = clean_tag_artist(tg.get("artist", "")) if tg.get("artist") else ""
        if t["artist"] and t["title"] and pa["method"] != "title_only":
            bare = squash(re.sub(r"\([^()]*\)|\[[^\[\]]*\]", " ", t["title"]))
            rk, lk = norm_key(bare), norm_key(t["artist"])
            left_elsewhere = left.get(lk, 0) - 1           # minus this file itself
            # an artist on the right must repeat over 3+ titles: covers of one song share a title too
            right_is_artist = (left.get(rk, 0) > 0 and left_elsewhere == 0) \
                or (len(right_titles[rk]) >= 3 and left_elsewhere == 0) \
                or (tag_artist and norm_key(tag_artist) == rk and norm_key(tag_artist) != lk)
            if right_is_artist:
                extra = squash(t["title"][len(bare):]) if t["title"].startswith(bare) else ""
                t["artist"], t["title"] = bare, t["artist"]
                if extra:
                    t["notes"].append(extra.strip("()[] "))
                pa["method"] += "_swapped"; pa["confidence"] = "medium"; swapped += 1
        elif not t["artist"] and tag_artist:
            t["artist"] = tag_artist
            pa["artist_source"] = "tag"; pa["confidence"] = "medium"; from_tag += 1
    print(f"  swapped title/artist: {swapped} · artist taken from tags: {from_tag}")

    print("\n[4/5] duplicates, overrides, seeds ...")
    by_title = defaultdict(list)
    for t in tracks:
        by_title[norm_key(t["title"])].append(t)
    ndup = 0
    for key, group in by_title.items():
        if len(group) < 2 or not key:
            continue
        known = {norm_key(t["artist"]) for t in group if t["artist"]}
        if len(known) <= 1:                       # one artist (or none) for this title: same song
            for t in group:
                t["dup_group"] = key[:24]
            ndup += 1
        else:                                     # different artists: group only exact artist matches
            for ak in known:
                g = [t for t in group if norm_key(t["artist"]) == ak]
                if len(g) > 1:
                    for t in g:
                        t["dup_group"] = (ak + "_" + key)[:24]
                    ndup += 1

    os.makedirs(a.out, exist_ok=True)
    ov_path = os.path.join(a.out, "library_overrides.json")
    if not os.path.exists(ov_path):
        with open(ov_path, "w", encoding="utf-8") as f:
            json.dump({}, f)
        print(f"  created empty {ov_path}")
    with open(ov_path, encoding="utf-8") as f:
        overrides = json.load(f)
    applied = 0
    for t in tracks:
        o = overrides.get(t["id"])
        if o:
            for k in ("artist", "title", "featured", "descriptors", "flags", "exclude"):
                if k in o:
                    t[k] = o[k]
            t["parse"]["confidence"] = "override"; applied += 1
    for t in tracks:
        if "long_form" in t["flags"]:
            t["exclude"] = t["exclude"] or True
    print(f"  duplicate groups: {ndup} · overrides applied: {applied}")

    seedable = [t for t in tracks if not t["exclude"] and "cover" not in t["flags"]]
    art = Counter()
    spellings = defaultdict(Counter)
    for t in seedable:
        for name in (squash(x) for x in COLLAB.split(t["artist"]) if squash(x)):
            k = norm_key(name)
            art[k] += 1
            spellings[k][name] += 1
    # display name: most common spelling, preferring one that is not ALL CAPS
    display = {k: max(c.items(), key=lambda kv: (not kv[0].isupper(), kv[1]))[0] for k, c in spellings.items()}
    desc = Counter(d for t in tracks for d in t["descriptors"])
    lib = {
        "schema": SCHEMA,
        "generated": dt.datetime.now().isoformat(timespec="seconds"),
        "root": root,
        "counts": {
            "files": len(tracks),
            "seedable": len(seedable),
            "excluded": sum(t["exclude"] for t in tracks),
            "with_artist": sum(bool(t["artist"]) for t in tracks),
            "by_confidence": dict(Counter(t["parse"]["confidence"] for t in tracks)),
            "by_method": dict(Counter(t["parse"]["method"] for t in tracks)),
            "hours_total": round(sum(t["duration_s"] or 0 for t in tracks) / 3600, 1),
        },
        "seeds": {
            "artists": [{"name": display[k], "tracks": n} for k, n in art.most_common()],
            "descriptors": [{"text": d, "count": n} for d, n in desc.most_common()],
        },
        "tracks": tracks,
    }

    print("\n[5/5] writing ...")
    with open(os.path.join(a.out, "library.json"), "w", encoding="utf-8") as f:
        json.dump(lib, f, ensure_ascii=False, indent=1)
    print(f"  ✔ library.json  ({len(tracks)} tracks, {len(art)} seed artists, {len(desc)} descriptors)")

    L = ["CROSSBONES library report", f"generated {lib['generated']}", f"root {root}", ""]
    L += [f"{k}: {v}" for k, v in lib["counts"].items()] + ["", "TOP 30 SEED ARTISTS"]
    L += [f"  {s['tracks']:3d}  {s['name']}" for s in lib["seeds"]["artists"][:30]]
    L += ["", "DESCRIPTORS (style words from ｜ segments)"] + [f"  {d['count']:3d}  {d['text']}" for d in lib["seeds"]["descriptors"]]
    L += ["", "NEEDS A LOOK: low/medium confidence (id | method | artist | title | file)"]
    for t in tracks:
        if t["parse"]["confidence"] in ("low", "medium"):
            L.append(f"  {t['id']} | {t['parse']['method']:<16} | {t['artist'] or '-':<28.28} | {t['title']:<40.40} | {t['file']}")
    L += ["", "EXCLUDED (long-form or override)"]
    for t in tracks:
        if t["exclude"]:
            L.append(f"  {t['id']} | {(t['duration_s'] or 0) / 60:6.1f} min | {t['file']}")
    L += ["", "DUPLICATE GROUPS"]
    groups = defaultdict(list)
    for t in tracks:
        if t["dup_group"]:
            groups[t["dup_group"]].append(t["file"])
    for g, fs in sorted(groups.items()):
        L.append(f"  [{g}]")
        L += [f"      {f}" for f in fs]
    with open(os.path.join(a.out, "library_report.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    print("  ✔ library_report.txt")
    c = lib["counts"]
    print(f"\nDone. {c['files']} files · {c['seedable']} seedable · {c['with_artist']} with an artist · "
          f"confidence {c['by_confidence']}\nCheck the NEEDS A LOOK section of library_report.txt; fix any line via "
          f"library_overrides.json and re-run.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
