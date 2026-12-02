# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Flask web app that runs a coordinate-agnostic **entity-resolution inference pipeline live** end-to-end on two locked CityJSON inputs (Source A = candidates, Source B = index), with each UI step driving a Celery task that produces the next pipeline artifact. Step 4 ("Spatial alignment") is a single **Run Alignment** click: RANSAC rigid transform from high-confidence matches, spatial re-matching, then the candidate layer is recoloured and a results card is shown (precision / recall / F1 tiles, then grouped rows: Data = index buildings + candidates, Matches = true / false / missed + merged matches (candidates matched to two or more index buildings), Alignment = mean residual, anchors, cutoff). (Older docs/code comments mention four sub-stages 4a–4d; the UI no longer has them, only the `/api/alignment/buildings/colors?stage=4a..4d` route still exists.)

The frontend uses CesiumJS (main 3D viewer) and Three.js (side-by-side building comparison), loaded via CDN — there is no JS build pipeline.

## Common commands

Local dev (Redis and a Celery worker must be running):

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
pip install -r demo_infrance_pipeline/requirements.txt   # heavier ML deps (faiss, xgboost, ...)
redis-server &
celery -A tasks.celery worker --loglevel=info &
python app.py                          # http://localhost:5000
```

One-time input setup (locks Source A/B to the two pipeline files and archives the rest):

```bash
bash scripts/setup_demo_inputs.sh        # --dry-run for preview
python scripts/prebake_cityjson.py       # generate .prebaked.json siblings
```

Docker (mirrors production layout — `web` on host port 5000, plus `worker` and `redis`):

```bash
docker-compose up --build
```

Standalone pipeline CLI (also runnable outside the app):

```bash
python demo_infrance_pipeline/inference.py                  # full pipeline up to align
python demo_infrance_pipeline/inference.py --stage classify # stop earlier
```

Tests (four layers: `tests/unit`, `tests/api`, `tests/integration`, `tests/ui`; see `tests/README.md`). They run in a one-off container based on the worker image:

```bash
scripts/run-tests.sh                  # unit + api (fast, ~3 s)
scripts/run-tests.sh -m integration   # full pipeline E2E (slow)
scripts/run-ui-tests.sh -v            # Playwright UI tests, needs the demo running
```

A few API/unit tests pin the locked Hague input file names (`10-248-580.city.json`, `TheHague3D_Batch_07_…`); they fail by design when `data/` holds other inputs such as the earthquake benchmark below.

## Architecture

Four-stage live pipeline driven by the existing Celery worker:

```
Step 1 (Features)  → preprocess + properties      (≈30–60 s cold)
Step 2 (BKAFI)     → blocking                     (≈seconds)
Step 3 (Matches)   → classify  (pre-alignment)    (≈seconds)
Step 4 (Alignment) → align + save + prebake       (≈seconds)
```

- **Per-input-hash cache:** every stage's output lives at `results_demo/cache/<input_hash>/`, where `input_hash` is a 16-char SHA-256 prefix over the two input file paths + sizes + mtimes + a config version. Same inputs → instant cache HITs on re-runs; different inputs auto-bust the cache.
- **Three-process runtime:** Flask web (`app.py`) ↔ Redis ↔ Celery worker (`tasks.py`). The single Celery task `pipeline_run(target_stage, ...)` calls `pipeline_stages.run_through(target_stage, cache_dir, ...)`, which chains all prerequisite stages, each independently cache-aware.
- **Legacy bridging:** after each stage the worker also populates Redis (`features:<file>`, `bkafi:flat`, `bkafi:by_file`) and rewrites `results_demo/demo_inference/demo_metrics_summary_seed1.json` from the cache_dir outputs. This keeps the existing `/api/building/*`, `/api/buildings/status`, `/api/classifier/summary` routes working unchanged.
- **Build-time coordinate pre-baking:** `scripts/prebake_cityjson.py` transforms CityJSON from EPSG:7415 / EPSG:28992 → WGS84. It walks **both** `data/` (locked Source A/B files) and `results_demo/cache/<hash>/` (the new aligned + post-disaster CityJSON files), so the viewer's fast WGS84 path works for all of them. The `pipeline_run` Celery task also calls `prebake_file()` on its alignment outputs at the end of `stage_align`.
- **DisasterSimulator translation override:** demo runs read translation magnitude from `config_demo.DEMO_CRS_TRANSLATION_MAX` (default 500 m). The upstream ±100 km would put post-disaster cands outside the WGS84 projection's valid extent — the override keeps them visible.
- **Building color coding** (in the 3D viewer, `static/js/cesium-cityjson-viewer.js:BUILDING_COLOR_MAP`):
  - Steps 1–3: blue / orange / yellow / green / red / darkgray (default → has features → has BKAFI → TP / FP / no-match)
  - Step 4 (final, `stage=4d`): `green` / `red` / `darkgray` plus `false_negative`. The extra map entries `cand_misaligned` / `anchor_cand` / `anchor_index` are only produced by the unused `4a`–`4c` colour stages.

## Key files

- `app.py` (~150 lines) — three pages (`/`, `/demo`, `/health`), blueprint registrations, one legacy job-status alias (`/api/jobs/<id>`). The routes live in per-topic blueprint packages (see `REFACTOR_STATUS.md`): `data_api/` (`/api/data`: file picker), `features_api/`, `bkafi_api/`, `building_api/`, `status_api/` (`/api/buildings/status`, `/api/classifier/summary`), plus shared helpers in `lib/` (`config.py`, `cache.py`, `id_utils.py`).
- `tasks.py` — `pipeline_run` Celery task + legacy `calculate_features` (kept for backward compat) + the legacy-bridging helpers (`_bridge_to_legacy` and friends).
- `pipeline/` — Flask blueprint at `/api/pipeline`: `start`, `status/<task_id>`, `manifest`, `cache`. Cache helpers in `pipeline/cache.py`.
- `align_api/` — Flask blueprint at `/api/alignment`: `status` (also reports `predamaged`), `anchors`, `matches/by_cand`, `matches/summary`, `cityjson?stage=misaligned|aligned|damaged_heights`, `cand/<id>`, `cand/<id>/cityjson`, `buildings/colors?stage=4a..4d`. Loaders cache file reads by mtime in `align_api/loaders.py`. (Package is named `align_api` rather than `alignment` to avoid colliding with `demo_infrance_pipeline/modules/alignment.py` on sys.path.)
- `demo_infrance_pipeline/` — self-contained inference pipeline bundle.
  - `pipeline_stages.py` — five cache-aware `stage_*` functions + `run_through(target_stage, …)`.
  - `inference.py` — thin CLI around `run_through`.
  - `modules/` — preprocess, properties, blocking, classify, RigidAligner, DisasterSimulator. `alignment.write_cands_cityjson` is the public CityJSON serializer.
  - `saved_models/` — committed; small XGBoost + BKAFI artifacts (~1 MB).
- `static/js/pipeline_runner.js` — generic Celery-task poller (`PipelineRunner.start(stage, {onProgress, onComplete, onError})`).
- `static/js/alignment.js` — Step 4 controller (`AlignmentStep.run / reset / reapplyColors`). One click runs the `alignment` stage, then fetches `/api/alignment/buildings/colors?stage=4d`, recolours the Source A layer and renders the results card (`_renderSummary`; counts come from `/api/alignment/matches/summary`, which adds `n_candidates` to the metrics file). When `/api/alignment/status` reports `predamaged`, it first swaps the Source A layer for the aligned variant (`cityjson?stage=aligned`).
- `static/js/demo.js` — main frontend controller (~3800 lines, refactor candidate). Calls `PipelineRunner` from each step button. Source A is always loaded from `/api/alignment/cityjson?stage=damaged_heights`.
- `tests/` — pytest suite (unit / api / integration / ui); `scripts/run-tests.sh`, `scripts/run-ui-tests.sh`.
- `static/js/cesium-cityjson-viewer.js`, `static/js/three-building-viewer.js` — the two 3D viewers.
- `templates/demo.html` — main UI; `templates/index.html` — landing page.
- `scripts/setup_demo_inputs.sh` — one-shot, idempotent input re-stager.
- `scripts/prebake_cityjson.py` — build-time CRS transform; honors `DATA_DIR` and `EXTRA_PREBAKE_DIRS`.
- `deploy/gunicorn.conf.py` — Gunicorn config (4 workers × 2 threads, 180 s timeout).
- `docker-compose.yml` — defines `web` (host 5000 → container 5000), `worker`, `redis`.

## Earthquake benchmark mode (`DEMO_PREDAMAGED=1`)

This IS the demo now: it runs on a pre-built synthetic earthquake benchmark (reference + already damaged, rotated, anonymised query, plus the optional extra collapse described below). One docker stack (`docker-compose.yml`: `web` on host port 5000, `worker`, `redis`); the flags `DEMO_PREDAMAGED=1` and `DEMO_ONE_TO_MANY=1` are set in the `Dockerfile` and in the compose file.

- `scripts/stage_earthquake_data.py --bundle <unzipped benchmark> --hague-dir "<repo>/data/RawCitiesData/The Hague" [--offset DX DY | --no-shift]` — replaces Source A/B in that data dir (run it only on a scratch/worktree copy). It restores real building ids on the query **for scoring only** (the matcher uses geometry), sets EPSG:7415 and places the query ~1.5 km from the reference (viewer-only placement; rotation is kept for RANSAC to recover), writes `data/RawCitiesData/The Hague/_predamaged_sidecar/` (`disaster_log.json` with the ground-truth R/t, `damaged_heights_only_cands.json` = candidates as the model sees them) and prebakes all viewer files.
- With the flag set, `tasks.pipeline_run` forces `apply_disaster=False` (DisasterSimulator would damage/rotate twice) and `stage_preprocess` copies the sidecar files into the run's cache dir (`_seed_predamaged_sidecar`).
- Viewer: Steps 1–3 show the candidates offset and rotated; after Step 4 `alignment.js` swaps the layer for the aligned variant so it snaps onto the index.
- Data layout: the **active** dataset is the only one in `data/RawCitiesData/The Hague/` (`Source A/query-local-collapsed.city.json` = candidates, `Source B/reference-lod22.city.json` = index, `_predamaged_sidecar/` = evaluation files). Older datasets live next to it in `data/RawCitiesData/_previous_versions/` (`hague_original/` = the first Hague demo; `earthquake_uncollapsed/` = the benchmark without the extra collapse) - they are not scanned by the app and not baked into the image (`.dockerignore`). To go back to an older dataset: swap the folders and unset the two flags (or check out git tag `backup/pre-eq-merge-2026-11-28`, which is the last pre-earthquake code).
- **Demo-only extra collapse (opt-in, changes the benchmark!)**: `stage_earthquake_data.py ... --collapse N --collapse-rows FRAC --merge-rows --out-query-name query-local-collapsed.city.json` additionally collapses N already-damaged buildings and a fraction of rows of attached buildings. Rules: volume only shrinks (collapse into itself); spread only into free space (checked against neighbours); one 3D affine map per solid (squash + horizontal lean of 10-45 degrees, steeper lean = lower), so every face stays planar; heavily squashed buildings become a rounded bounding prism; no pure rotations; intact anchors are never touched. With `--merge-rows` a fallen row becomes ONE candidate (pile of rubble) and the sidecar `disaster_log.json` gets `merged: {candidate_id: [index ids]}` and `collapsed: {...}` for transparency. The unmodified staged data can be kept in `data/_eq_original/`. **Metrics from such a run are not the paper's benchmark numbers** - say so wherever they are quoted.
- **One-to-many matching (`DEMO_ONE_TO_MANY=1`, Step 4 only)**: in `pipeline_stages.post_align_knn_block` a candidate whose aligned footprint covers >= 50% of two or more index buildings is matched to all of them (`final_score = 0.5 + 0.5 x coverage`); every other candidate keeps plain 1-NN. Purely geometric (no ids); evaluation reads `merged` from the sidecar (`_load_gt_members`). `matches_by_cand.json` also stores `nearest` (the 12 spatially nearest index buildings, or all covered ones; the pairs window shows K of them = the Step 2 parameter) used by the "After Step 4" pairs view; the "Step 2 blocking" view shows only the classifier-scored shortlist. Both env vars must be set on `web` **and** `worker` (see `docker-compose.eq.yml`).
- Redis caches `building:*` and `find-file:*` for hours; clear them after changing the routes or the data.
- Comparison window fixes: `/api/building/find-file/<id>?source=A|B` restricts the lookup (both files can hold the same id; index pairs come from Source B); `/api/building/single` prefers the 3D solid over the flat LoD0 parent. Redis caches `building:*` and `find-file:*` for hours - clear them after changing such routes.
- Observed numbers depend on the staged data. Plain benchmark (all 864 building ids, min 5 surfaces): rotation error about 0.05 degrees, mean residual about 1.4 m, 862 TP / 2 FP / 2 FN (P = R about 0.998). Damage in that data is not only vertical: 606 of 864 buildings have a footprint that differs by more than 2% (223 by more than 10%); intact anchors are unchanged. With the extra collapse + merged rows + one-to-many (680 candidates): 864 TP / 9 FP / 0 FN, mean residual about 1.5 m (read the exact values off the alignment results card).

## Step navigation and pairs window (desktop + phone)

- Desktop sidebar has **Run all steps** (`#run-all-btn`); each step button works without ticking a layer first.
- Building card and the "Find the Best Match" pairs window show a uniform 4-chip strip (1 Features · 2 Blocking · 3 Classifier · 4 Alignment). Clicking a chip runs that step from the window (`runStepFromWindow` in `demo.js`): it waits for fresh scores, then rebuilds the comparison **in place** (no close/reopen). The reveal button runs Step 3 first when needed ("Run Step 3 & reveal").
- `buildingBkafiCache` is dropped whenever the `[step2, step3, step4]` completion signature changes, so the pairs table never shows stale 0% scores.

## Phone UI

`static/js/mobile-viewer-tools.js` adds, in the header of the slide-up "3D Viewer" panel: **Run all** (clicks Steps 1-4 one after another) and **Layers** (load/unload + the transparency toggle for each layer). The progress pill (`#loading-overlay`) is a small non-blocking capsule over the map. "Show Matches on Map" re-opens the map panel on phones. CSS is at the end of `static/css/demo.css`.

## Demo video

`docs/demo_video.mp4` (+ `.srt`, `demo_video_poster.png`) is the ICDE demo video, linked from `README.md`. It is a binary snapshot: after UI changes (headings, results-card labels) it can go stale and must be re-recorded. The build tooling (ffmpeg, Whisper, Playwright scripts) is not in this repo.

## Deploy

- Production = this checkout, `docker compose up -d --build` (deploys are pull-based: the host pulls from `main`, nothing is pushed to it).
- `scripts/install_deploy_hook.sh` installs a `post-merge` git hook (lives in `.git/hooks`, not versioned: re-run it in a fresh checkout). After a merge/pull that lands on `main` it runs `scripts/deploy_local.sh` in the background (rebuild, wait for `/health`, log to `.deploy.log`; no automatic rollback). Merges done on github.com do not trigger it; use `scripts/auto_deploy.sh` (fetch, ff-only, rebuild, health check, rollback on failure) or a self-hosted runner for that.
- The `worker` service overrides the image HEALTHCHECK (which probes the web port) with `celery inspect ping`; before that it showed "unhealthy" although it worked.
- GitHub repo: `techInbalby/demo_app_geomatch` (renamed from `demo_app_pdm_3dSAGER`; old URLs redirect). Branches other than `main` are merged and deleted; `feature/registration-crs-alignment` (2 commits from April, not merged) is kept.

- **Clean server:** `git clone`, add `.env`, `docker compose up -d --build`, `scripts/install_deploy_hook.sh`. The active dataset (Source A/B + `_predamaged_sidecar` in `data/RawCitiesData/The Hague/`, about 14 MB) is tracked in git; `.prebaked.json` files are created during the image build. Older datasets (`data/RawCitiesData/_previous_versions/`, `data/_eq_original/`) are NOT in git, keep them in the separate data zip. The host's web-server vhost (reverse proxy to port 5000) and its TLS certificates are host configuration, not part of this repo.

## Environment variables

Read by `app.py`, `deploy/gunicorn.conf.py`, and `scripts/prebake_cityjson.py`:

- `REDIS_URL` (default `redis://redis:6379/0`)
- `CACHE_TTL_SECONDS` (default `21600`)
- `CESIUM_ION_TOKEN` (optional — basemap in `demo.html`)
- `FLASK_ENV` (`development` enables Flask debug)
- `PORT` (default `5000`)
- `GUNICORN_WORKERS`, `GUNICORN_THREADS`, `GUNICORN_TIMEOUT`, `GUNICORN_BIND`, `GUNICORN_MAX_REQUESTS`, `GUNICORN_MAX_REQUESTS_JITTER`
- `DATA_DIR` (default `/app/data` in Docker)
- `EXTRA_PREBAKE_DIRS` (comma-separated list; default `<repo>/results_demo/cache`)
- `DEMO_PREDAMAGED` (default unset; `1` = inputs are already damaged/transformed, see "Earthquake benchmark mode"). Must be set on **both** `web` and `worker`.
- `DEMO_MIN_SURFACES` (default `5`, only read when `DEMO_PREDAMAGED=1`): minimum surfaces per building.

## Gotchas

- Source A and Source B directories follow the **inference pipeline's convention** — Source A = cands, Source B = index. The demo is locked to one CityJSON per source (`scripts/setup_demo_inputs.sh` enforces this).
- The legacy confidence cutoff `CONFIDENCE_THRESHOLD = 0.5` is hardcoded at `lib/config.py:37` and `tasks._LEGACY_THRESHOLD`; the alignment match threshold is **0.40** (`pipeline_stages.DEFAULT_MATCH_THRESHOLD`) — not the source-paper's 0.65. We tuned downward because the demo uses a 500 m DisasterSim translation (vs. the source paper's ±100 km, which would put cands outside the WGS84 projection's valid extent and break the viewer). In the 500 m regime the look-alikes the classifier surfaces stay spatially closer to real index buildings, compressing the score distribution; the actual demo-regime peak F1 sits at 0.40 (F1 ≈ 0.86, P ≈ 0.77, R ≈ 0.96 on the locked Hague inputs). Don't "fix" this by raising it back — that's how you get F1 ≈ 0.77 advertised on a pipeline that actually works fine.
- Aligned CityJSON keys are `bag_<id>` (e.g. `bag_0518100000208854`); `matches.csv` and `anchor_pairs.json` use the **raw** numeric ID. The Cesium viewer's `idMapping` resolves both, and `alignment/loaders.build_sub_stage_colors` keys responses by raw IDs.
- `RigidAligner._write_cityjson` writes to `config.FilePaths.results_path`; `stage_align` overrides this to the run's cache_dir for the duration of `aligner.run()`. Single-worker assumption (fine for the demo today).
- The first cold pipeline run takes ~1–3 min. `PipelineRunner` polls `/api/pipeline/status` every 500 ms and surfaces `{stage, message, elapsed_s}` so the UI shows a live label, not a static spinner.
- `anchor_pairs.json` is empty (`n_anchors: 0`) in the default post-align-blocking mode (the 1-NN pool has no geometric score, so nothing passes the 0.8 filter); the anchor count actually used by RANSAC is `alignment_info.json:n_anchor_pairs`. `/api/alignment/anchors` is therefore empty too.
- The aligner's "translation error" log line is relative to the coordinate origin, so it is dominated by (rotation error × distance from origin) for RD coordinates (~458 km). Judge alignment by rotation error and `mean_residual_m`, not by that line.
- By default preprocessing keeps only buildings with ≥ 10 surfaces (`min_surfaces=10`); everything else is dropped from the pipeline entirely (not featurized, matched or aligned). It also removes the 1-surface LoD0 footprints that share an id with their BuildingPart. With `DEMO_PREDAMAGED=1` the minimum is `DEMO_MIN_SURFACES` (default 5; a closed box has 6) and the solid wins an id collision (`_process_file(..., prefer_larger=True)`). Just lowering the minimum without `prefer_larger` makes feature computation fail (QHull error on flat footprints) and the worker pool hang.
- `__pycache__/`, `logs/`, and `results_demo/cache/` are runtime artifacts. `results_demo/`, `data/`, `saved_model_files/`, and `*.zip` are gitignored.
