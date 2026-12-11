# CROSSBONES: new repository — how to set it up

The zip holds the whole repository (no `.git` folder), so the commits are yours.
Built from CROSSFADE commit `b966060`: `crossbones/` moved to the root, plus the new link step.

## 1. Unzip

Unzip so you get one folder, e.g. `C:\Users\<you>\repos\CROSSBONES\`, with `README.md`, `index.html`, `tools\` directly inside it.
(Delete this `APPLY.md` afterwards if you don't want it in the repo.)

## 2. Bring over your local data and keys (if you ran anything in the old folder)

These are gitignored and were not in the zip:

```powershell
copy <CROSSFADE>\crossbones\tools\.env  CROSSBONES\tools\.env
robocopy <CROSSFADE>\crossbones\tools\crossbones_data  CROSSBONES\tools\crossbones_data /E
```

## 3. Check it works (no network, synthetic fixtures)

```powershell
cd CROSSBONES\tools
py tests\test_xb_urls.py          # expect: ALL PASS (SYNTHETIC fixtures)
```

## 4. Make it a repository

On GitHub: create an **empty** repository named `CROSSBONES` (no README, no .gitignore, no licence).

```powershell
cd CROSSBONES
git init -b main
git add -A
git status --short                 # make sure no .env and no crossbones_data are listed
git commit -m "CROSSBONES: own repo (from CROSSFADE b966060) + YouTube link step (MusicBrainz, then YouTube API)"
git remote add origin https://github.com/N-Herling-Mk1/CROSSBONES.git
```

Push when you're ready (not done here). For the site: Settings > Pages > Deploy from branch `main`, folder `/ (root)`.

## 5. Optional, later: CROSSFADE side

The CROSSFADE repo still has `crossbones/`. After Project 3 is in, you can point the skull button at the new site and
remove the old folder; nothing in CROSSBONES depends on it.

## What changed besides the move

- `tools/xb_urls.py` (new): artist + title -> one YouTube watch URL. MusicBrainz URL relationships first, YouTube Data API second.
- `tools/xb_queue.py` (new): `py xb_queue.py --fill` -> `crossbones_data\queue.csv`.
- `tools/xb_tools.py`: `vet_track` and `add_pick` use the resolver; every pick records `video` and `url_source`.
- `tools/tests/test_xb_urls.py` (new): 17 checks on synthetic fixtures, no network.
- `.env.example`: `XB_MB_URL_LOOKUPS`; site pages, READMEs and the plan updated for the new paths.
