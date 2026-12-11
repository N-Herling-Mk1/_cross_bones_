"""
===============================================================================
   CROSSBONES · xb_agent.py  (local agent: an Ollama model driving the tools)
   -------------------------------------------------------------------------
   Free and offline: a local model (Ollama) plans, calls the CROSSBONES tools
   (xb_tools.py), and records vetted picks. Same tools and log as the MCP server.

   Setup once:
     1. Install Ollama (https://ollama.com), then:  ollama pull qwen3:8b
        (any tool-calling model works; set XB_OLLAMA_MODEL in .env to change it)
     2. Build the corpus and index first:  py xb_corpus.py   then   py xb_rag.py build

   Usage:
     py xb_agent.py "three tracks between Rob Zombie and dark outlaw country that I don't own"
     py xb_agent.py "..." --picks 5 --max-steps 20
     py xb_agent.py --list                 # show recorded picks with ids
     py xb_agent.py --rate <pick_id> 1     # your rating: 1 liked, 0 neutral, -1 disliked

   Each session: transcript in <data>/agent/<run>.json, every step in log/events.jsonl.
===============================================================================
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import xb_tools                    # noqa: E402
from xb_common import env          # noqa: E402

SYSTEM = """You are CROSSBONES, a music-discovery agent. You work only through the tools you are given.

Goal: find songs the user does NOT already own that fit their request, preferring songs that sit between genres.

Rules (follow all of them):
1. Song titles must come from a tool result (artist_singles, corpus_search, artist_doc). Never name a song from memory.
2. Record every recommendation with add_pick. add_pick vets the song; if it refuses, drop that song and move on.
3. Every reason must rest on facts from the corpus tools. Put the source URLs you relied on in add_pick's sources.
4. Prefer artists the user does not own (frontier, or corpus_search with exclude_library=true).
5. Stop once you have added the requested number of picks, or if a tool reports the budget is used up.
6. Finish with a short plain-text summary: each pick (artist - title), its verdict, and one line on why it fits.

A good path: library_profile -> frontier or corpus_search(exclude_library=true) -> artist_doc ->
fetch_artist (only if artist_doc has nothing) -> artist_singles -> add_pick."""


def ollama_chat(messages, tools, model, url):
    body = {"model": model, "messages": messages, "stream": False,
            "options": {"temperature": 0.3, "num_ctx": 16384}}
    if tools:
        body["tools"] = tools
    req = urllib.request.Request(url.rstrip("/") + "/api/chat", data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read().decode("utf-8"))


def short(obj, n=160):
    s = json.dumps(obj, ensure_ascii=False)
    return s if len(s) <= n else s[: n - 1] + "…"


def main():
    ap = argparse.ArgumentParser(description="CROSSBONES local agent (Ollama + tools)")
    ap.add_argument("request", nargs="?", help="what you want, in plain words")
    ap.add_argument("--data", default="crossbones_data")
    ap.add_argument("--picks", type=int, default=3, help="how many picks to aim for (default 3)")
    ap.add_argument("--max-steps", type=int, default=16, help="model turns before it must stop (default 16)")
    ap.add_argument("--max-calls", type=int, default=None, help="live API calls allowed (default XB_MAX_CALLS or 60)")
    ap.add_argument("--model", default=env("XB_OLLAMA_MODEL", "qwen3:8b"))
    ap.add_argument("--list", action="store_true", help="list recorded picks and exit")
    ap.add_argument("--rate", nargs=2, metavar=("PICK_ID", "RATING"), help="rate a pick: 1, 0 or -1")
    a = ap.parse_args()

    run = xb_tools.init(a.data, script="xb_agent", max_calls=a.max_calls)
    if a.list:
        for p in xb_tools.list_picks(limit=200)["picks"]:
            print(f"  {p['id']}  [{p['status']:<8}] {p['verdict']:<12} {p['artist']} - {p['title']}")
        return 0
    if a.rate:
        print(xb_tools.record_feedback(a.rate[0], int(a.rate[1])))
        return 0
    if not a.request:
        ap.error("give a request, or use --list / --rate")

    url = env("XB_OLLAMA_URL", "http://localhost:11434")
    tools = xb_tools.schemas()
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"{a.request}\n\n(Aim for {a.picks} picks.)"}]
    print("======================================================")
    print("   CROSSBONES · xb_agent")
    print("======================================================")
    print(f"   Run      : {run.id}")
    print(f"   Model    : {a.model} @ {url}")
    print(f"   Tools    : {len(tools)} · max steps {a.max_steps} · live-call budget {run.max_calls}")
    print(f"   Request  : {a.request}")
    print("======================================================\n")
    run.event("agent_start", request=a.request, model=a.model, picks=a.picks, max_steps=a.max_steps)

    final, t0 = None, time.time()
    for step in range(1, a.max_steps + 1):
        try:
            resp = ollama_chat(messages, tools, a.model, url)
        except (urllib.error.URLError, ConnectionError) as e:
            print(f"✖ Can't reach Ollama at {url}: {e}\n  Is it running?  ollama serve   /   ollama pull {a.model}")
            run.event("agent_error", error=str(e)); return 1
        msg = resp.get("message", {})
        calls = msg.get("tool_calls") or []
        messages.append({"role": "assistant", "content": msg.get("content", ""), "tool_calls": calls} if calls
                        else {"role": "assistant", "content": msg.get("content", "")})
        run.event("agent_step", step=step, tool_calls=[c["function"]["name"] for c in calls],
                  text=(msg.get("content") or "")[:500])
        if not calls:
            final = msg.get("content", "")
            break
        for c in calls:
            name, args = c["function"]["name"], c["function"].get("arguments") or {}
            if isinstance(args, str):                       # some models send a JSON string
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {}
            res = xb_tools.call(name, args)
            print(f"[{step:2d}/{a.max_steps}] {name}({short(args, 70)})  ->  {short(res)}   "
                  f"[{time.time() - t0:5.0f}s · live calls {run.stats['calls']}]")
            messages.append({"role": "tool", "tool_name": name, "content": json.dumps(res, ensure_ascii=False)[:6000]})
    if final is None:                                       # step limit: ask for the summary without tools
        messages.append({"role": "user", "content": "Step limit reached. Summarise your picks now. No more tools."})
        final = ollama_chat(messages, None, a.model, url).get("message", {}).get("content", "")

    os.makedirs(os.path.join(a.data, "agent"), exist_ok=True)
    tpath = os.path.join(a.data, "agent", f"{run.id}.json")
    with open(tpath, "w", encoding="utf-8") as f:
        json.dump({"run": run.id, "model": a.model, "request": a.request, "messages": messages, "final": final},
                  f, ensure_ascii=False, indent=1)
    added = [p for p in xb_tools.list_picks(limit=500)["picks"]]
    mine = [p for p in xb_tools._load("picks.json", {}).values() if p.get("run") == run.id]
    run.end(steps=step, picks_added=len(mine))
    print("\n------------------------------------------------------")
    print(final.strip() if final else "(no summary)")
    print("------------------------------------------------------")
    print(f"Picks recorded this session: {len(mine)} (all-time {len(added)})")
    for p in mine:
        print(f"  {p['id']}  {p['verdict']:<12} {p['artist']} - {p['title']}")
    print(f"Rate them:  py xb_agent.py --rate <id> 1|0|-1      transcript: {tpath}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
