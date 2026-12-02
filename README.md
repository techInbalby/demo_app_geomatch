# PDA Pipeline Demo

Interactive web demo for **post-disaster assessment (PDA)**: a **coordinate-agnostic entity-resolution pipeline for 3D city models**. It matches buildings between two CityJSON datasets using only their 3D geometry (no shared identifiers, no shared coordinates), then recovers the spatial alignment from the confident matches. The pipeline runs **live** on the server; every UI step triggers a Celery task.

**Live demo:** https://geomatch-pdm.dds.technion.ac.il/demo

### Demo video (4 min)

<a href="https://youtu.be/6bml4MmfmDI"><img src="docs/demo_video_poster.png" alt="Watch the demo video on YouTube" width="480"></a>

Click the picture to watch it on YouTube (https://youtu.be/6bml4MmfmDI). The same file is in the repo as [`docs/demo_video.mp4`](https://github.com/techInbalby/demo_app_geomatch/raw/main/docs/demo_video.mp4), with subtitles in `docs/demo_video.srt` (they are also burned into the video). English narration. The damage in the demo is simulated, so precision and recall are exact; they are the numbers of this scenario, not a general benchmark.

![stack: Flask · Celery · Redis · CesiumJS · Three.js](https://img.shields.io/badge/stack-Flask%20%C2%B7%20Celery%20%C2%B7%20Redis%20%C2%B7%20CesiumJS%20%C2%B7%20Three.js-blue)

## The four steps

| Step | What happens | Viewer |
|---|---|---|
| 1. Geometric featurization | Per-building geometric features (volume, compactness, aligned bounding box, …) | candidates turn orange |
| 2. Geometric blocking | BKAFI nearest-neighbour search shortlists *K* index buildings per candidate (K is adjustable) | buildings with candidates turn yellow |
| 3. Match classification | A trained XGBoost classifier scores each shortlisted pair | green = true match, red = false positive, grey = no match |
| 4. Spatial alignment | RANSAC rigid transform from high-confidence matches, then spatial re-matching within a distance cutoff (adjustable) | candidate layer is aligned onto the index; results card shows precision / recall / F1, index and candidate counts, true / false / missed matches and mean residual |

Clicking a building opens its properties and a side-by-side Three.js comparison with its candidate pairs.

Source A = **candidates** (e.g. a new, possibly damaged observation), Source B = **index** (the reference model). The demo is locked to one CityJSON file per source.

## Quick start

### Docker (mirrors production)

```bash
docker-compose up --build        # web on http://localhost:5000, plus worker and redis
```

### Local development

Redis and a Celery worker must be running:

```bash
python -m venv venv && source venv/bin/activate
pip install -r requirements.txt
pip install -r demo_infrance_pipeline/requirements.txt   # heavier ML deps (faiss, xgboost, ...)
redis-server &
celery -A tasks.celery worker --loglevel=info &
python app.py                                            # http://localhost:5000
```

### Inputs

CityJSON inputs live in `data/RawCitiesData/The Hague/Source A/` and `.../Source B/` (git-ignored). Stage them with:

```bash
bash scripts/setup_demo_inputs.sh      # locks Source A/B to the two pipeline files (--dry-run to preview)
python scripts/prebake_cityjson.py     # build WGS84 *.prebaked.json files for the viewer
```

The first cold run takes about 1–3 minutes; afterwards results are cached under `results_demo/cache/<input_hash>/` and re-runs are instant. The hash covers both input paths, sizes and modification times, so different inputs never reuse a cache.

The pipeline can also be run without the web app:

```bash
python demo_infrance_pipeline/inference.py                   # preprocess → … → align
python demo_infrance_pipeline/inference.py --stage classify  # stop earlier
```

### Earthquake benchmark

The demo runs on a pre-built synthetic earthquake-damage benchmark (already damaged, rotated and anonymised query), with an optional extra collapse of buildings and whole rows (one candidate matching several index buildings in Step 4). The damage is simulated, not captured from real destruction, so its metrics are not the original benchmark's. One docker stack; the active data is in `data/RawCitiesData/The Hague/`, older datasets in `data/RawCitiesData/_previous_versions/`. See *Earthquake benchmark mode* in `CLAUDE.md`.

## Project structure

```
app.py                       pages (/, /demo, /health) + blueprint registration
tasks.py                     Celery task pipeline_run + legacy bridging to Redis/JSON
pipeline/                    /api/pipeline  – start, status, manifest, cache
align_api/                   /api/alignment – status, anchors, matches, cityjson, colours
data_api/ features_api/ bkafi_api/ building_api/ status_api/   per-topic API blueprints
lib/                         shared config, Redis cache helpers, id utilities
demo_infrance_pipeline/      self-contained pipeline (pipeline_stages.py, inference.py,
                             modules/, saved_models/)
static/js/                   demo.js (controller), alignment.js, pipeline_runner.js,
                             cesium-cityjson-viewer.js, three-building-viewer.js
templates/                   demo.html, index.html
scripts/                     setup_demo_inputs.sh, prebake_cityjson.py, run-tests.sh, …
tests/                       unit / api / integration / ui
deploy/                      gunicorn config
```

## HTTP API (overview)

| Prefix | Routes |
|---|---|
| `/api/pipeline` | `POST /start` (`{"stage": "features\|blocking\|matching\|alignment", "nn_count"?, "post_align_knn_cutoff"?}`), `GET /status/<task_id>`, `GET /manifest`, `DELETE /cache` |
| `/api/alignment` | `GET /status`, `/anchors`, `/matches/by_cand`, `/matches/summary`, `/cityjson?stage=misaligned\|aligned\|damaged_heights`, `/cand/<id>`, `/cand/<id>/cityjson`, `/buildings/colors?stage=4a..4d` |
| `/api/data` | `GET /files`, `POST /select`, `GET /file`, `GET /file/<path>` |
| `/api` | `POST /features/calculate`, `GET /building/features/<id>`, `GET /building/bkafi/<id>`, `GET /building/matches/<id>`, `GET /building/single/<id>`, `GET /building/find-file/<id>`, `GET /buildings/status`, `GET /classifier/summary`, `GET /jobs/<task_id>` |

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `REDIS_URL` | `redis://redis:6379/0` | Redis connection |
| `CACHE_TTL_SECONDS` | `21600` | TTL of cached API payloads |
| `CESIUM_ION_TOKEN` | – | optional Cesium Ion basemap (falls back to OpenStreetMap) |
| `FLASK_ENV` | – | `development` enables Flask debug |
| `PORT` | `5000` | web port |
| `GUNICORN_*` | see `deploy/gunicorn.conf.py` | workers, threads, timeout, bind, … |
| `DATA_DIR` | `/app/data` (Docker) | root scanned by `prebake_cityjson.py` |
| `EXTRA_PREBAKE_DIRS` | `results_demo/cache` | extra dirs to prebake |
| `DEMO_PREDAMAGED` | unset | `1` = inputs already damaged/transformed (earthquake benchmark); set on web **and** worker |
| `DEMO_ONE_TO_MANY` | unset | `1` = Step 4 may match one candidate to several index buildings (collapsed rows); web **and** worker |

Notable constants: the alignment match threshold is `pipeline_stages.DEFAULT_MATCH_THRESHOLD = 0.40` (tuned for the demo's 500 m translation regime); the legacy confidence cutoff is `lib/config.py:CONFIDENCE_THRESHOLD = 0.5`. Coordinates are EPSG:7415 / EPSG:28992 (RD New); the viewer uses pre-baked WGS84 files.

## Tests

```bash
scripts/run-tests.sh                  # unit + api (fast)
scripts/run-tests.sh -m integration   # full pipeline end to end
scripts/run-ui-tests.sh -v            # Playwright UI tests (demo must be running)
```

`scripts/run-tests.sh` derives the docker image and network names from the checkout directory (override with `COMPOSE_PROJECT_NAME`, `TEST_IMAGE`, `TEST_NETWORK`). `docker-compose.yml` references a git-ignored `.env`; create an empty one (`touch .env`) on a fresh checkout or CI runner. See `tests/README.md`. Some tests pin the default Hague input file names and fail on other inputs by design.

## License and attribution

Apache License 2.0 (`3dSAGER_LICENSE`). The inference pipeline in `demo_infrance_pipeline/` is derived from the open-source 3dSAGER project (https://github.com/BarGenossar/3dSAGER, https://arxiv.org/abs/2511.06300, authors Bar Genossar, Sagi Dalyot, Roee Shraga, Avigdor Gal); please cite it if you use this work. Third-party components (Flask, Celery, XGBoost, CesiumJS, Three.js, …) keep their own permissive licenses; see `NOTICE`.
