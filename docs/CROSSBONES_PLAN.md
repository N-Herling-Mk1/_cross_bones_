# CROSSBONES — plan and workstreams

Nathan "Steve_" Herling · CROSSFADE side project (not graded) · Dec 4, 2026 · updated Dec 11, 2026
Site: `plan.html` and one page per workstream. This file is the downloadable copy.

## 1. What it is

The end user sees **auto-generated music selections**: songs are scored by the BEARDOWN / FORGE genre models, a
**taste model learned from the user's votes** ranks them, and **stations** come out of the results.

The 10-genre models are the instrument, not the answer. Most songs Steve likes score weakly on every genre, so the
top genre is noise; the full genre mix, how mixed a song is, how much the models disagree, and the models' embeddings
are the signal. The weights that turn those into "will I like this" are learned, first from the library (implicit
likes), then from votes.

```
your library ─┐                               ┌─> stations (clusters)
candidates ───┼─> genre models (5) ─> features ┼─> taste model (per station) ─> ranked selections ─> votes
corpus / RAG ─┘   probabilities, φ, uncertainty └─> agent: finds candidates, explains picks      ▲        │
                                                                                                 └────────┘
```

## 2. Decisions so far

| Decision | Why |
|---|---|
| Free sources only (MusicBrainz, Wikidata, Wikipedia, YouTube Data API key, Last.fm key, local models) | no running costs; the paid Claude API is not used |
| Nothing in the repo downloads audio from YouTube or reads its pages; the key is optional | terms of service; without a key, links come from MusicBrainz only |
| Own repository (Dec 11); scripts in `tools/`; data and keys local, gitignored | CROSSFADE repo had grown large; public repo |
| One YouTube link per pick: MusicBrainz URL relationships first, YouTube Data API second (Dec 11) | redundancy from two free, sanctioned sources; no page scraping |
| Use the genre mix, two-part uncertainty and embeddings, never just the top genre | liked songs sit between genres |
| Taste weights learned: library as implicit likes, then votes; Bayesian, Thompson sampling | few votes early; uncertainty decides what to ask about |
| Stations learned by clustering the library in embedding space | stations come from the music, not hand definitions |
| MongoDB `crossbones` database on the local 9.0.8 server, separate from `crossfade` | Project 3 tests drop and rebuild `crossfade` |
| Every score keyed by (model version, recipe hash) | retrains never mix with old scores |
| Score with all five bundles | better read on model disagreement; shared feature cache keeps it cheap |
| Fix mk3 windowing: 30-second windows, not one squashed full-song image | training saw 30-second clips |
| Tabular features: measure parity (Step A), then regenerate tables and retrain (Step B) | removes the Kaggle-CSV dependency; needed for an own dataset |

## 3. Workstreams

Five streams, each with its own page. Owner: Steve (with Claude). Code folders are created when a stream starts.

### WS-1 Models — audio to scores, then the taste model
- **Status:** planned. Prerequisites known (bundles + `features.py` in INFO_698_experiments).
- **Part 1, trusted scoring:** mel check (`validate_mel_recipe` vs `images_mel/`), tabular check (new, Step A),
  end-to-end check (held-out GTZAN tracks must reproduce each bundle's `metrics.json` accuracy).
  `xb_examine.py`: import the 698 code (`XB_GENRE_REPO`), five bundles, shared 30-second feature cache, mk3 fix,
  per song and model: window probabilities, song average, φ, Laplace uncertainty (MC dropout for comparison).
  Writes to MongoDB, resumes by asking which songs lack the current recipe.
- **Part 2, taste:** starting score from the library (density ratio, library vs candidates, on PCA'd φ);
  stations (Gaussian mixture on φ); Bayesian logistic per station with a shared prior; Thompson sampling.
- **Part 3, own dataset:** Step B regenerated tables + retrain; multi-label (sigmoid) genre head on φ trained with
  weak corpus tags; artist-level splits. Audio stays private; features and metadata are kept.
- **Outputs:** `tracks.scores`, `embeddings`, `windows`, `stations`.
- **Risks:** tabular mismatch; domain shift from GTZAN; CPU-only run time (hours for ~900 songs).

### WS-2 Database — MongoDB `crossbones`
- **Status:** designed.
- **Collections:** `tracks` (Project 3 shape + embedded `scores[]`), `embeddings`, `windows`, `votes` (append-only),
  `stations`, `artists` (corpus), `picks`, `profile`, `sessions`.
- **Rules:** `$jsonSchema` validator per collection; unique `(track, model, recipe)`; audio never stored (path + hash);
  spectrograms and feature caches as `.npz` files (path + hash); `events.jsonl` stays the append-only log.
- **Work:** `xb_db.py` (one access module for every script), validators and indexes, import of existing JSON
  (library, corpus, picks, vet), `mongodump` backup routine.
- **Risk:** schema churn while Models settles; mitigated by versioned validators.

### WS-3 RAG — corpus and retrieval
- **Status:** built and tested offline (`xb_corpus.py`, `xb_rag.py`); not yet run live.
- **Next:** first live corpus run (25 seeds, then all); move artist documents into `artists`; small hand-labelled
  retrieval check (does a query return the right artists?); optional Last.fm similar lists;
  retrieval over session summaries (agent episodic memory).
- **Risks:** popularity bias (obscure/AI-generated artists have no text); text describes labels, not sound.

### WS-4 Agent — tools, memory, guardrails (uses RAG)
- **Status:** built and tested offline: 11 tools, local Ollama agent, MCP server (mcp 1.x and 2.x).
- **Next:** memory tiers — profile (learned weights, stations, stated rules), per-session summaries, strategy hit
  rates; new tools: `score_track` (WS-1), station tools, `remember` / `recall` / `profile`.
  Rule: only votes and explicit statements write the profile.
- **Measure:** agent picks vs plain frontier ranking on the user's ratings; invented songs caught by `vet_track`.
- **Risk:** local models plan poorly over many steps; keep tools coarse and guardrails in code.

### WS-5 UI — local full-stack site
- **Status:** planned.
- **Stack:** Flask + MongoDB on `127.0.0.1`, audio served from the local library folder, pattern from the 698 app.
- **Pages:** player + 👍/👎/skip per station (first); picks (likely hit vs exploration); library map (2-D view of φ,
  coloured by station); stations; agent sessions.
- **Votes record:** track, station, vote, time, rank shown, exploration flag, model version.
- **Can start early:** the player and voting work on the library alone, before scores exist (global station).

## 4. Milestones and dependencies

| # | Milestone | Stream | Depends on | Status |
|---|---|---|---|---|
| M0 | Foundations: site pages, library, corpus, RAG, tools, agent, MCP (offline-tested) | 3, 4 | — | done |
| M0.5 | Own repo; link step: `xb_urls.py` + `xb_queue.py` → `queue.csv` (tested on synthetic fixtures) | 3, 4 | M0 | done |
| M1 | First live run: library, corpus (25 → all), index, one agent session, `xb_queue.py --fill` | 3, 4 | M0.5 | next |
| M2 | Database online: `crossbones` db, validators, `xb_db.py`, JSON imported | 2 | M1 | next |
| M3 | Trusted scoring: three checks pass; library scored into the database | 1 | M2 | planned |
| M4 | Stations + starting scores | 1 | M3 | planned |
| M5 | Site v1: player + voting | 5 | M2 | planned |
| M6 | Taste model per station + Thompson sampling | 1, 5 | M4, M5 | planned |
| M7 | Agent memory + model tools | 4 | M2, M3 | planned |
| M8 | Own dataset: Step B retrain, multi-label head | 1 | M3 + votes | later |

Parallel tracks: M2 and M5 can run beside M3; RAG/agent work is independent of the models until M7.
Timing: Project 3 is due Dec 13 — CROSSBONES M1 is small; M2 onward after Project 3 is in.

## 5. Open questions

1. Path to the local INFO_698_experiments checkout; does `data/raw/` hold `genres_original/`, both CSVs, `images_mel/`?
2. GPU (CUDA) or CPU only? librosa version on the machine vs the one used for training?
3. Last.fm as an extra source, or MusicBrainz + Wikidata only?
4. Which local model for the agent (default `qwen3:8b`)?
