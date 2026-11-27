import os
import json
import re
import sys
import time
from pathlib import Path

import numpy as np
import joblib
import pandas as pd
from celery import Celery
import redis

BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / 'data'
RESULTS_DIR = BASE_DIR / 'results_demo'
PIPELINE_CACHE_ROOT = RESULTS_DIR / 'cache'

# Make the bundled inference pipeline importable.
_PIPELINE_DIR = BASE_DIR / 'demo_infrance_pipeline'
if str(_PIPELINE_DIR) not in sys.path:
    sys.path.insert(0, str(_PIPELINE_DIR))
# Make scripts/ importable so we can call prebake_file() directly on stage_align outputs.
_SCRIPTS_DIR = BASE_DIR / 'scripts'
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

DEMO_RESULTS_JSON = RESULTS_DIR / 'demo_inference' / 'demo_detailed_results_XGBClassifier_seed1.json'
JOBLIB_PATH = DATA_DIR / 'property_dicts' / 'Hague_demo_130425_demo_inference_vector_normalization=True_seed=1.joblib'
PARQUET_PATH = DATA_DIR / 'property_dicts' / 'features.parquet'

REDIS_URL = os.getenv('REDIS_URL', 'redis://redis:6379/0')
DEFAULT_CACHE_TTL = int(os.getenv('CACHE_TTL_SECONDS', '21600'))

celery = Celery('tasks', broker=REDIS_URL, backend=REDIS_URL)
celery.conf.update(task_track_started=True)


def _redis_client():
    return redis.Redis.from_url(REDIS_URL, decode_responses=True)


def _json_default(value):
    if isinstance(value, (np.integer, np.floating)):
        return value.item()
    if isinstance(value, np.ndarray):
        return value.tolist()
    return str(value)


def _cache_set_json(key, payload, ttl=DEFAULT_CACHE_TTL):
    client = _redis_client()
    client.set(key, json.dumps(payload, default=_json_default), ex=ttl)


def _cache_get_json(key):
    client = _redis_client()
    raw = client.get(key)
    if not raw:
        return None
    return json.loads(raw)


def _build_features_from_parquet(parquet_path: Path):
    df = pd.read_parquet(parquet_path)
    building_features = {}
    for row in df.itertuples(index=False):
        building_id = str(row.building_id)
        feature_name = str(row.feature_name)
        value = row.value
        building_features.setdefault(building_id, {})[feature_name] = value
    return building_features


@celery.task(name='tasks.calculate_features')
def calculate_features(file_path):
    if PARQUET_PATH.exists():
        building_features = _build_features_from_parquet(PARQUET_PATH)
        cache_key = f'features:{file_path}'
        _cache_set_json(cache_key, building_features)
        _cache_set_json(f'features_ids:{file_path}', list(building_features.keys()))
        return {
            'cache_key': cache_key,
            'building_count': len(building_features)
        }

    if not JOBLIB_PATH.exists():
        raise FileNotFoundError(f'Joblib file not found at {JOBLIB_PATH}')

    with open(JOBLIB_PATH, 'rb') as f:
        property_dicts = joblib.load(f)

    building_ids = set()
    if isinstance(property_dicts, dict) and len(property_dicts) > 0:
        first_feature = list(property_dicts.values())[0]
        if isinstance(first_feature, dict) and 'cands' in first_feature:
            building_ids = set(str(bid) for bid in first_feature['cands'].keys())

    building_features = {}
    for building_id in building_ids:
        building_id_str = str(building_id)
        building_features[building_id_str] = {}
        for feature_name, feature_data in property_dicts.items():
            if isinstance(feature_data, dict) and 'cands' in feature_data:
                cands_dict = feature_data['cands']
                key_to_use = None
                if building_id_str in cands_dict:
                    key_to_use = building_id_str
                else:
                    for key in cands_dict.keys():
                        if str(key) == building_id_str:
                            key_to_use = key
                            break
                if key_to_use is not None:
                    value = cands_dict[key_to_use]
                    if isinstance(value, (np.integer, np.floating)):
                        value = float(value)
                    elif isinstance(value, np.ndarray):
                        value = value.tolist()
                    building_features[building_id_str][feature_name] = value

    cache_key = f'features:{file_path}'
    _cache_set_json(cache_key, building_features)
    # Store compact ID-only list so /api/buildings/status avoids loading 6.5 MB of features
    _cache_set_json(f'features_ids:{file_path}', list(building_features.keys()))

    return {
        'cache_key': cache_key,
        'building_count': len(building_features)
    }


# ---------------------------------------------------------------------------- #
# Online inference pipeline — Step 1–4 driver                                  #
# ---------------------------------------------------------------------------- #

@celery.task(bind=True, name='tasks.pipeline.run')
def pipeline_run(self, target_stage, cands_path, index_path, input_hash,
                 seed=1, match_threshold=None, apply_disaster=True,
                 post_align_blocking=True,
                 nn_count=None, post_align_knn_cutoff=None):
    """
    Run pipeline stages up to and including `target_stage`. Each stage is
    individually cache-aware, so unnecessary work is skipped on re-runs.

    After stage_align the two generated CityJSON files (post_disaster_cands
    and aligned_candidates_seed{N}) are pre-baked in place so the viewer can
    fetch the WGS84 variant directly.

    `post_align_blocking` defaults to True for the demo: after RANSAC succeeds
    the BKAFI candidate pool is replaced by per-cand 1-NN against the full
    index in post-alignment coordinates. Lifts blocking recall from ~47% to
    ~93% end-to-end F1 in the 500 m translation regime.
    `match_threshold` defaults to 0.0 when post_align_blocking is on (linear-
    taper score, threshold 0 accepts every nearest within the cutoff) or
    DEFAULT_MATCH_THRESHOLD (0.40) in hybrid mode.
    """
    # Import lazily so the celery module can be imported in environments that
    # don't have the full pipeline dependency tree (e.g. CI for the web layer
    # alone). When this task actually runs in the worker, all deps are present.
    import pipeline_stages
    import prebake_cityjson

    # Pre-damaged inputs (e.g. the earthquake benchmark): the cands are already
    # damaged and transformed, so DisasterSimulator must not be applied again.
    # Off by default -> unchanged behaviour.
    if os.environ.get('DEMO_PREDAMAGED') == '1':
        apply_disaster = False

    # Mode-dependent threshold default — mirrors inference.py's CLI behaviour.
    if match_threshold is None:
        match_threshold = 0.0 if post_align_blocking else pipeline_stages.DEFAULT_MATCH_THRESHOLD

    cache_dir = PIPELINE_CACHE_ROOT / input_hash
    cache_dir.mkdir(parents=True, exist_ok=True)
    started_at = time.time()

    def progress_cb(stage, message):
        self.update_state(
            state='PROGRESS',
            meta={
                'stage': stage,
                'message': message,
                'elapsed_s': round(time.time() - started_at, 1),
            },
        )

    summary = pipeline_stages.run_through(
        target_stage, cache_dir,
        cands_path=cands_path,
        index_path=index_path,
        seed=seed,
        match_threshold=match_threshold,
        apply_disaster=apply_disaster,
        post_align_blocking=post_align_blocking,
        nn_count=nn_count,
        post_align_knn_cutoff=post_align_knn_cutoff,
        progress_cb=progress_cb,
    )

    # Pre-bake CityJSON outputs so the viewer's WGS84 fast-path is ready when
    # the frontend asks for them. `damaged_heights_only_cands.json` is written
    # by stage_preprocess, so we prebake it regardless of target_stage; the
    # alignment outputs only exist after stage_align.
    progress_cb(target_stage, 'pre-baking CityJSON outputs')
    prebake_stubs = ['damaged_heights_only_cands.json']
    if target_stage == 'align':
        prebake_stubs += ['post_disaster_cands.json', f'aligned_candidates_seed{seed}.json']
    for stub in prebake_stubs:
        p = cache_dir / stub
        if p.exists():
            prebaked = p.with_suffix('').with_suffix('.prebaked.json')
            # Skip if prebaked is up to date.
            if prebaked.exists() and prebaked.stat().st_mtime >= p.stat().st_mtime:
                continue
            try:
                prebake_cityjson.prebake_file(p)
            except Exception as e:
                # Don't fail the whole run if prebake fails — viewer can fall back to raw.
                print(f"[pipeline_run] prebake of {p.name} failed: {e}")

    # Bridge new-pipeline outputs to the legacy demo's Redis + JSON consumers
    # so the existing /api/building/*, /api/buildings/status,
    # /api/classifier/summary routes keep working unchanged.
    progress_cb(target_stage, 'bridging to legacy demo routes')
    try:
        _bridge_to_legacy(cache_dir, cands_path, target_stage)
    except Exception as e:
        print(f"[pipeline_run] legacy bridging failed (non-fatal): {e}")

    summary['input_hash'] = input_hash
    summary['elapsed_s'] = round(time.time() - started_at, 1)
    return summary


# ---------------------------------------------------------------------------- #
# Legacy bridging — translate cache_dir outputs into the Redis keys + JSON     #
# files the existing /api/* routes expect.                                      #
# ---------------------------------------------------------------------------- #

_LEGACY_THRESHOLD = 0.5   # matches CONFIDENCE_THRESHOLD in app.py


def _bridge_to_legacy(cache_dir: Path, cands_path: str, target_stage: str) -> None:
    cands_basename = Path(cands_path).name

    # The frontend may pass either the basename or the relative path under
    # data/ for a given file. Mirror both so legacy lookups hit.
    keys = [
        cands_basename,
        f"RawCitiesData/The Hague/Source A/{cands_basename}",
    ]

    touched_redis = False

    prop_path = cache_dir / "property_dict.joblib"
    if prop_path.exists():
        property_dict = joblib.load(prop_path)
        building_features = _transpose_property_dict(property_dict)
        ids = list(building_features.keys())
        for k in keys:
            _cache_set_json(f'features:{k}', building_features)
            _cache_set_json(f'features_ids:{k}', ids)
        touched_redis = True

    scored_path = cache_dir / "scored_pairs.joblib"
    blocking_path = cache_dir / "blocking_pairs.joblib"
    classify_or_align = target_stage in ('classify', 'align')

    if scored_path.exists() and classify_or_align:
        scored_pairs = joblib.load(scored_path)
        bkafi_flat = _scored_to_bkafi_flat(scored_pairs)
        _cache_set_json('bkafi:flat', bkafi_flat)
        _cache_set_json('bkafi:by_file', {cands_basename: bkafi_flat})

        # Legacy demo_inference JSONs — kept in sync so the existing /api/
        # classifier/summary and similar routes continue to work.
        metrics_payload = _compute_legacy_metrics(scored_pairs, cands_basename)
        legacy_metrics_path = RESULTS_DIR / 'demo_inference' / 'demo_metrics_summary_seed1.json'
        legacy_metrics_path.parent.mkdir(parents=True, exist_ok=True)
        with open(legacy_metrics_path, 'w', encoding='utf-8') as f:
            json.dump(metrics_payload, f, indent=2, default=_json_default)

        detailed = {cands_basename: bkafi_flat}
        legacy_detailed_path = RESULTS_DIR / 'demo_inference' / 'demo_detailed_results_XGBClassifier_seed1.json'
        with open(legacy_detailed_path, 'w', encoding='utf-8') as f:
            json.dump(detailed, f, default=_json_default)
        touched_redis = True

    elif blocking_path.exists() and target_stage == 'blocking':
        # Step 2 should colour cands yellow ("has_pairs") even though we
        # don't have classifier scores yet. Populate bkafi:flat with stubs
        # whose predicted_label/confidence are 0; the classify stage will
        # later overwrite this with real scores.
        pair_list = joblib.load(blocking_path)
        bkafi_flat = _pairs_only_to_bkafi_flat(pair_list)
        _cache_set_json('bkafi:flat', bkafi_flat)
        _cache_set_json('bkafi:by_file', {cands_basename: bkafi_flat})
        touched_redis = True

    # (No stamp bump needed — the in-process buildings-status cache was
    # removed; every request now reads bkafi:flat from Redis fresh.)
    _ = touched_redis  # kept above for readability; intentionally unused now


def _transpose_property_dict(property_dict: dict) -> dict:
    """{attr: {'cands': {bid: val}, 'index': {...}}} -> {bid: {attr: val}}."""
    if not property_dict:
        return {}
    first_attr = next(iter(property_dict.values()))
    cands_dict = first_attr.get('cands', {}) if isinstance(first_attr, dict) else {}
    out = {str(bid): {} for bid in cands_dict.keys()}
    for attr_name, sides in property_dict.items():
        if not isinstance(sides, dict):
            continue
        for raw_bid, value in sides.get('cands', {}).items():
            bid = str(raw_bid)
            if isinstance(value, (np.integer, np.floating)):
                value = float(value)
            elif isinstance(value, np.ndarray):
                value = value.tolist()
            out.setdefault(bid, {})[attr_name] = value
    return out


def _scored_to_bkafi_flat(scored_pairs) -> dict:
    """List of (cand_id, index_id, score) → {cand_id: {possible_matches: [...]}}."""
    by_cand = {}
    for cid, iid, score in scored_pairs:
        cand_key = str(cid)
        entry = by_cand.setdefault(cand_key, {'possible_matches': []})
        score_f = float(score)
        entry['possible_matches'].append({
            'index_id': str(iid),
            'confidence': score_f,
            'predicted_label': 1 if score_f >= _LEGACY_THRESHOLD else 0,
            'true_label': 1 if str(cid) == str(iid) else 0,
        })
    for cand_key in by_cand:
        by_cand[cand_key]['possible_matches'].sort(key=lambda m: -m['confidence'])
    return by_cand


def _pairs_only_to_bkafi_flat(pair_list) -> dict:
    """List of (cand_id, index_id) → {cand_id: {possible_matches: [...]}}.

    Used at the blocking stage, before the classifier has run: every entry
    gets confidence=0 and predicted_label=0 so /api/buildings/status will
    set has_pairs=True and match_status=no_match for every cand."""
    by_cand = {}
    for entry in pair_list:
        # blocking_pairs.joblib stores either 2-tuples or 3-tuples; accept both.
        if len(entry) >= 2:
            cid, iid = entry[0], entry[1]
        else:
            continue
        cand_key = str(cid)
        obj = by_cand.setdefault(cand_key, {'possible_matches': []})
        obj['possible_matches'].append({
            'index_id': str(iid),
            'confidence': 0.0,
            'predicted_label': 0,
            'true_label': 1 if str(cid) == str(iid) else 0,
        })
    return by_cand


def _compute_legacy_metrics(scored_pairs, cands_basename: str) -> dict:
    tp = fp = fn = 0
    cand_set = set()
    pos_pairs = 0
    for cid, iid, score in scored_pairs:
        cand_set.add(str(cid))
        same = str(cid) == str(iid)
        if same:
            pos_pairs += 1
        predicted = float(score) >= _LEGACY_THRESHOLD
        if predicted and same:
            tp += 1
        elif predicted and not same:
            fp += 1
        elif not predicted and same:
            fn += 1
    precision = tp / max(tp + fp, 1)
    recall = tp / max(tp + fn, 1)
    f1 = (2 * precision * recall) / max(precision + recall, 1e-9)
    per_file = {
        'candidates_in_file': len(cand_set),
        'potential_matches_in_index': pos_pairs,
        'potential_matches_in_blocking': pos_pairs,
        'threshold_precision': round(precision, 4),
        'threshold_recall_overall': round(recall, 4),
        'threshold_recall_blocking': round(recall, 4),
        'threshold_recall_matching': round(recall, 4),
        'threshold_f1_score': round(f1, 4),
        'threshold_true_positives': tp,
        'threshold_false_positives': fp,
        'threshold_false_negatives': fn,
        'threshold_total_false_negatives': fn,
        'threshold_false_negatives_in_blocking': fn,
        'threshold_false_negatives_not_in_blocking': 0,
        'best_match_precision': round(precision, 4),
        'best_match_recall_overall': round(recall, 4),
        'best_match_recall_blocking': round(recall, 4),
        'best_match_recall_matching': round(recall, 4),
        'best_match_f1_score': round(f1, 4),
        'best_match_true_positives': tp,
        'best_match_false_positives': fp,
        'best_match_false_negatives': fn,
        'best_match_total_false_negatives': fn,
        'best_match_false_negatives_in_blocking': fn,
        'best_match_false_negatives_not_in_blocking': 0,
    }
    return {
        'XGBClassifier': {
            'model_name': 'XGBClassifier',
            **per_file,
            'file_metrics': {cands_basename: per_file},
        }
    }
