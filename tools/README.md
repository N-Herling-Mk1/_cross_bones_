# CROSSBONES tools

Finds songs you don't own, between genres, from your own library outward, and ends with one YouTube link per song
to examine (`queue.csv`). Free sources only. Nothing here downloads audio or reads YouTube web pages.
Site pages: `index.html` (overview) and `layout.html` at the repo root.

Run everything from this folder (`tools`). Data lands in `crossbones_data\` here; it and `.env` are gitignored.

## Setup

    py -m pip install -r requirements.txt
    copy .env.example .env        # then set XB_CONTACT, and YT_API_KEY (free) for the YouTube fallback

## Pipeline (scripts)

| Step | Command | Writes (in crossbones_data) |
|---|---|---|
| 1a library | `py xb_library.py "<music folder>"` | library.json, library_report.txt, library_overrides.json |
| 2a corpus | `py xb_corpus.py --limit 25`, then `py xb_corpus.py` | corpus/artists, index.json, frontier.json, corpus_report.txt |
| 2b index | `py xb_rag.py build` (test: `py xb_rag.py query "dark swampy country"`) | rag/ |
| 1b search (optional, needs key) | `py xb_search.py --plan`, then `py xb_search.py` | candidates.json, queries.jsonl, candidates_review.csv |
| 2d queue | `py xb_queue.py --fill` | queue.csv (one YouTube link per pick), picks.json and vet.json updated |

## YouTube links (`xb_urls.py`)

Each pick's link is found once, in this order, and the source is recorded (`url_source`):

1. **MusicBrainz URL relationships** (no key). The recording search that vets the song gives the matching recordings;
   up to `XB_MB_URL_LOOKUPS` (default 3) of them are looked up with `inc=url-rels`, and the first live YouTube video
   link is used. One extra call per recording, at MusicBrainz's 1 request/s.
2. **YouTube Data API** (free key), only when MusicBrainz has no link. Strict artist + title match; an
   "Artist - Topic" channel beats the artist's own channel, which beats any other strict match. 100 quota units per
   search, capped at `XB_MAX_YT` per session or run.

No link from either: the pick stays in the queue with an empty URL. `py xb_queue.py --fill --retry` tries again
(after adding a key, or the next day's quota). `--no-youtube` spends no quota.

Tests (synthetic fixtures, no network): `py tests\test_xb_urls.py`

## Agent layer (same 11 tools, two ways to drive them)

Tools (`xb_tools.py`): library_profile, library_search, corpus_search, artist_doc, frontier, fetch_artist,
artist_singles, vet_track, add_pick, list_picks, record_feedback.

Guardrails live in the tools: no download tool; `add_pick` refuses songs you own and songs `vet_track`
rejects (no strict MusicBrainz or YouTube match); live calls capped per session (XB_MAX_CALLS, XB_MAX_YT).

**Local agent (free, offline):** install Ollama, `ollama pull qwen3:8b`, then

    py xb_agent.py "three tracks between Rob Zombie and dark outlaw country that I don't own"
    py xb_agent.py --list
    py xb_agent.py --rate <pick_id> 1        # 1 liked, 0 neutral, -1 disliked: re-weights the frontier

**MCP server (Claude Desktop or any MCP client):** `py xb_mcp.py --list` shows the tools. In Claude Desktop:
Settings > Developer > Edit Config, add (real paths, doubled backslashes), restart:

    "mcpServers": { "crossbones": { "command": "py",
        "args": ["C:\\...\\CROSSBONES\\tools\\xb_mcp.py", "--data", "C:\\...\\CROSSBONES\\tools\\crossbones_data"] } }

## Memory and log

- `log/events.jsonl` - append-only: every API call, match decision, tool call, vet verdict, pick, rating, agent step (run id on each).
- `cache/<source>/` - every API response; re-runs cost no calls.
- `picks.json`, `feedback.jsonl`, `vet.json`, `queue.csv`, `agent/<run>.json` (session transcripts).

## Status (Dec 11, 2026)

Checked offline: library parser on 910 real filenames; RAG, all 11 tools, the MCP server (real MCP client
round trip) and the agent loop on labeled synthetic test data with stubbed API replies.
Dec 11: moved to its own repo; YouTube links via MusicBrainz then the YouTube API (`xb_urls.py`, `xb_queue.py`),
tested on synthetic fixtures (`tests/`).
Not yet run live: MusicBrainz / Wikidata / Wikipedia / YouTube calls and a real Ollama model.
