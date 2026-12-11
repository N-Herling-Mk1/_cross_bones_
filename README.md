# CROSSBONES

Side project of [CROSSFADE](https://github.com/N-Herling-Mk1/INFO_579_Fa26_Proj1_CROSSFADE) (INFO 579, not graded).
It finds songs you don't own, between genres, starting from your own library, and ends each find with one YouTube
link to the song to examine. It then scores songs with the BEARDOWN / FORGE genre models and learns your taste from
your votes (planned).

Nathan "Steve_" Herling

## Layout

| Path | What |
|---|---|
| `index.html`, `plan.html`, `layout.html`, `models.html`, `database.html`, `rag.html`, `agent.html`, `ui.html` | project site (static; GitHub Pages from the repo root) |
| `assets/` | site styles and images |
| `docs/CROSSBONES_PLAN.md` | plan and workstreams, plain text |
| `tools/` | the Python scripts: library, corpus, retrieval, agent tools, link step, MCP server. See `tools/README.md` |

## Ground rules

- Free sources only: MusicBrainz, Wikidata, Wikipedia, YouTube Data API (free key), Last.fm (free key), local models.
- Nothing here downloads audio or reads YouTube web pages. Links come from MusicBrainz URL relationships, then the
  official YouTube Data API.
- Keys live in `tools/.env` (gitignored). Your data lives in `tools/crossbones_data/` (gitignored).

## Quick start (Windows, from `tools`)

    py -m pip install -r requirements.txt
    copy .env.example .env            # set XB_CONTACT, and YT_API_KEY for the YouTube fallback
    py xb_library.py "<music folder>"
    py xb_corpus.py --limit 25
    py xb_rag.py build
    py xb_agent.py "three tracks between Rob Zombie and dark outlaw country that I don't own"
    py xb_queue.py --fill             # -> crossbones_data\queue.csv, one YouTube link per pick
