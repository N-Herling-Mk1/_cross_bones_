"""
===============================================================================
   CROSSBONES · step 2b · xb_rag.py  (retrieval index over the corpus)
   ------------------------------------------------------------------
   Turns corpus/artists/*.json into text chunks and a local vector index.
   Free and offline after the first model download:
     backend "st"     sentence-transformers (all-MiniLM-L6-v2, ~90 MB, CPU is fine)
                      pip install sentence-transformers
     backend "tfidf"  pure numpy fallback, used automatically if the above is missing

   Every chunk keeps its sources (MusicBrainz / Wikidata / Wikipedia URLs), so an
   answer built on a retrieved chunk can cite where each fact came from.

   Usage:
     py xb_rag.py build                    # (re)build the index from the corpus
     py xb_rag.py query "swampy occult country with heavy riffs" -k 8

   Files in <data>/rag/: chunks.jsonl, vectors.npy, meta.json (+ tfidf_vocab.json)
===============================================================================
"""

import argparse
import datetime as dt
import json
import math
import os
import re
import sys
import time
from collections import Counter

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from xb_common import Run  # noqa: E402

ST_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
TOKEN = re.compile(r"[^\W_]+", re.UNICODE)


# ----------------------------------------------------------------------------- chunks
def doc_to_chunks(doc):
    """One facts chunk per artist, plus the Wikipedia summary split into ~80-word windows."""
    wd = doc.get("wikidata") or {}
    lab = lambda key: ", ".join(x["label"] for x in wd.get(key, []))  # noqa: E731
    years = doc.get("life_span") or {}
    facts = [f"{doc['name']}" + (f" ({doc['disambiguation']})" if doc.get("disambiguation") else ""),
             f"type: {doc.get('type') or '?'}; country: {doc.get('country') or lab('country') or '?'}; "
             f"active: {years.get('begin', '?')} to {years.get('end') or 'present'}"]
    genres = list(dict.fromkeys(doc.get("mb_genres", []) + [x["label"] for x in wd.get("genres", [])]))
    if genres:
        facts.append("genres: " + ", ".join(genres))
    if doc.get("mb_tags"):
        facts.append("tags: " + ", ".join(doc["mb_tags"][:10]))
    if wd.get("influenced_by"):
        facts.append("influenced by: " + lab("influenced_by"))
    if doc.get("related"):
        facts.append("related artists: " + "; ".join(f"{r['name']} ({r['type']})" for r in doc["related"][:15]))
    if wd.get("labels"):
        facts.append("labels: " + lab("labels"))
    srcs = {k: v.get("url") for k, v in (doc.get("sources") or {}).items()}
    base = {"mbid": doc["mbid"], "artist": doc["name"], "in_library": bool(doc.get("library_tracks")), "sources": srcs}
    out = [{**base, "id": f"{doc['mbid']}:facts", "kind": "facts", "text": ". ".join(facts)}]
    wp = doc.get("wikipedia") or {}
    words = (wp.get("summary") or "").split()
    for i in range(0, len(words), 80):
        out.append({**base, "id": f"{doc['mbid']}:wp{i // 80}", "kind": "wikipedia",
                    "text": f"{doc['name']}: " + " ".join(words[max(0, i - 15): i + 80])})   # 15-word overlap
    return out


def load_chunks(corpus_dir):
    adir = os.path.join(corpus_dir, "artists")
    chunks = []
    for fn in sorted(os.listdir(adir)) if os.path.isdir(adir) else []:
        if fn.endswith(".json"):
            with open(os.path.join(adir, fn), encoding="utf-8") as f:
                chunks += doc_to_chunks(json.load(f))
    return chunks


# ----------------------------------------------------------------------------- embedding backends
def _st_model():
    from sentence_transformers import SentenceTransformer  # optional dependency
    return SentenceTransformer(ST_MODEL)


def _tok(text):
    return [t.lower() for t in TOKEN.findall(text) if len(t) > 1]


def tfidf_fit(texts):
    df = Counter()
    for t in texts:
        df.update(set(_tok(t)))
    vocab = {w: i for i, (w, c) in enumerate(sorted(df.items())) if c >= 1}
    n = len(texts)
    idf = np.zeros(len(vocab), dtype=np.float32)
    for w, i in vocab.items():
        idf[i] = math.log((1 + n) / (1 + df[w])) + 1.0
    return vocab, idf


def tfidf_embed(texts, vocab, idf):
    m = np.zeros((len(texts), len(vocab)), dtype=np.float32)
    for r, t in enumerate(texts):
        for w, c in Counter(_tok(t)).items():
            j = vocab.get(w)
            if j is not None:
                m[r, j] = (1 + math.log(c)) * idf[j]
    norms = np.linalg.norm(m, axis=1, keepdims=True)
    return m / np.where(norms == 0, 1, norms)


class Index:
    """Loaded retrieval index. query() returns chunks with cosine scores."""

    def __init__(self, data_dir):
        self.dir = os.path.join(data_dir, "rag")
        meta_path = os.path.join(self.dir, "meta.json")
        if not os.path.exists(meta_path):
            raise FileNotFoundError("RAG index not built: run  py xb_rag.py build")
        self.meta = json.load(open(meta_path, encoding="utf-8"))
        with open(os.path.join(self.dir, "chunks.jsonl"), encoding="utf-8") as f:
            self.chunks = [json.loads(l) for l in f if l.strip()]
        self.vec = np.load(os.path.join(self.dir, "vectors.npy"))
        self._model = None
        if self.meta["backend"] == "tfidf":
            v = json.load(open(os.path.join(self.dir, "tfidf_vocab.json"), encoding="utf-8"))
            self.vocab, self.idf = v["vocab"], np.array(v["idf"], dtype=np.float32)

    def embed(self, texts):
        if self.meta["backend"] == "st":
            self._model = self._model or _st_model()
            return self._model.encode(texts, normalize_embeddings=True, show_progress_bar=False)
        return tfidf_embed(texts, self.vocab, self.idf)

    def query(self, text, k=8, exclude_library=False, artist=None):
        if not self.chunks:
            return []
        q = self.embed([text])[0]
        scores = self.vec @ q
        order = np.argsort(-scores)
        out = []
        for i in order:
            c = self.chunks[i]
            if exclude_library and c["in_library"]:
                continue
            if artist and c["artist"].casefold() != artist.casefold():
                continue
            out.append({**c, "score": round(float(scores[i]), 4)})
            if len(out) >= k:
                break
        return out


def build(data_dir, backend="auto", run=None):
    chunks = load_chunks(os.path.join(data_dir, "corpus"))
    rdir = os.path.join(data_dir, "rag")
    os.makedirs(rdir, exist_ok=True)
    texts = [c["text"] for c in chunks]
    use = backend
    if backend == "auto":
        try:
            import sentence_transformers  # noqa: F401
            use = "st"
        except ImportError:
            use = "tfidf"
    t0 = time.time()
    print(f"  {len(chunks)} chunks · backend {use}")
    if use == "st":
        model = _st_model()
        vec = model.encode(texts, normalize_embeddings=True, batch_size=64, show_progress_bar=True) \
            if texts else np.zeros((0, 384), dtype=np.float32)
    else:
        vocab, idf = tfidf_fit(texts)
        vec = tfidf_embed(texts, vocab, idf)
        with open(os.path.join(rdir, "tfidf_vocab.json"), "w", encoding="utf-8") as f:
            json.dump({"vocab": vocab, "idf": idf.tolist()}, f)
    np.save(os.path.join(rdir, "vectors.npy"), np.asarray(vec, dtype=np.float32))
    with open(os.path.join(rdir, "chunks.jsonl"), "w", encoding="utf-8") as f:
        for c in chunks:
            f.write(json.dumps(c, ensure_ascii=False) + "\n")
    meta = {"backend": use, "model": ST_MODEL if use == "st" else "tfidf", "chunks": len(chunks),
            "artists": len({c["mbid"] for c in chunks}), "built": dt.datetime.now().isoformat(timespec="seconds"),
            "seconds": round(time.time() - t0, 1)}
    with open(os.path.join(rdir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=1)
    if run:
        run.event("rag_build", **meta)
    return meta


def main():
    ap = argparse.ArgumentParser(description="CROSSBONES retrieval index")
    ap.add_argument("cmd", choices=["build", "query"])
    ap.add_argument("text", nargs="?", default="")
    ap.add_argument("-k", type=int, default=8)
    ap.add_argument("--data", default="crossbones_data")
    ap.add_argument("--backend", default="auto", choices=["auto", "st", "tfidf"])
    a = ap.parse_args()
    if a.cmd == "build":
        print("======================================================")
        print("   CROSSBONES · xb_rag build")
        print("======================================================")
        run = Run(a.data, "xb_rag")
        print("[1/2] reading corpus and embedding ...")
        meta = build(a.data, a.backend, run)
        run.end(**{k: v for k, v in meta.items() if k in ("chunks", "artists")})
        print(f"[2/2] saved {os.path.join(a.data, 'rag')}  ({meta['chunks']} chunks, {meta['artists']} artists, "
              f"{meta['seconds']} s)\n")
        return 0
    idx = Index(a.data)
    for r in idx.query(a.text, k=a.k):
        print(f"{r['score']:.3f}  {r['artist']:<28.28} [{r['kind']}] {r['text'][:110]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
