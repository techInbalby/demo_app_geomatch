#!/usr/bin/env python3
"""
stage_earthquake_data.py - stage the earthquake damage benchmark as demo inputs.

Reads the benchmark bundle (reference / query / damage CityJSON + private
ground truth) and writes, under `<hague-dir>`:

  Source B/reference-lod22.city.json     the reference, byte-for-byte
  Source A/query-local-anonymous.city.json
        the query with
          * the real building ids restored - used ONLY for scoring/colouring;
            the matcher itself works on geometry only,
          * `referenceSystem` set to EPSG:7415,
          * optionally a coarse, arbitrary offset (`--offset`) so the viewer can
            draw it on the globe. Rotation is untouched: the pipeline must
            recover rotation + translation from its own anchors in Step 4.
  _predamaged_sidecar/disaster_log.json          evaluation: R_crs, t_crs, damage factors
  _predamaged_sidecar/damaged_heights_only_cands.json (+ .prebaked.json)
        the candidates as the model sees them (rotated + shifted), the viewer's
        layer for Steps 1-3 until alignment snaps it into place

Run it with the pipeline's dependencies available (e.g. inside the app image):

    python scripts/stage_earthquake_data.py --bundle <unzipped outputs dir> \
        --hague-dir "data/RawCitiesData/The Hague" [--offset 1100 -1000 | --no-shift]

Only run it against a scratch/worktree copy of data/ - it REPLACES the contents
of Source A / Source B in `--hague-dir`.
"""
import argparse
import json
import re
import shutil
import sys
from pathlib import Path

import numpy as np

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "demo_infrance_pipeline"))
sys.path.insert(0, str(REPO / "demo_infrance_pipeline" / "modules"))
sys.path.insert(0, str(REPO / "scripts"))

REF_NAME = "reference-lod22.city.json"
QUERY_NAME = "query-local-anonymous.city.json"
DAMAGE_NAME = "damage-lod22.city.json"
GT_NAME = "ground-truth-private.json"
CRS_URI = "https://www.opengis.net/def/crs/EPSG/0/7415"


def std_id(raw: str) -> str:
    """Same rule as preprocess_hague._standardize_key."""
    if "bag_" in raw:
        return raw.split("bag_")[1]
    if "NL.IMBAG.Pand." in raw:
        return raw.split("NL.IMBAG.Pand.")[1].split("-0")[0]
    return raw


def world_xy(doc):
    t, s = doc["transform"]["translate"], doc["transform"]["scale"]
    v = np.asarray(doc["vertices"], dtype=np.float64)
    return v[:, :2] * np.asarray(s[:2]) + np.asarray(t[:2])


def shift_extent(ext, dx, dy):
    if not ext or len(ext) != 6:
        return ext
    return [ext[0] + dx, ext[1] + dy, ext[2], ext[3] + dx, ext[4] + dy, ext[5]]


def restore_ids_and_place(query, q2s, offset_xy):
    # --- restore ids on keys + children/parents ---
    new_objs = {}
    for key, obj in query["CityObjects"].items():
        new_key = q2s[key]
        for rel in ("children", "parents"):
            if rel in obj:
                obj[rel] = [q2s[k] for k in obj[rel]]
        new_objs[new_key] = obj
    query["CityObjects"] = new_objs

    # --- placement ---
    dx, dy = offset_xy
    if dx or dy:
        query["transform"]["translate"][0] += dx
        query["transform"]["translate"][1] += dy
        for obj in query["CityObjects"].values():
            if "geographicalExtent" in obj:
                obj["geographicalExtent"] = shift_extent(obj["geographicalExtent"], dx, dy)
        md = query.setdefault("metadata", {})
        if "geographicalExtent" in md:
            md["geographicalExtent"] = shift_extent(md["geographicalExtent"], dx, dy)
    query.setdefault("metadata", {})["referenceSystem"] = CRS_URI
    return query


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, help="dir with the benchmark CityJSON files")
    ap.add_argument("--hague-dir", required=True, help='e.g. "data/RawCitiesData/The Hague"')
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--offset", nargs=2, type=float, metavar=("DX", "DY"), default=[1100.0, -1000.0],
                   help="metres between reference centroid and query centroid (default 1100 -1000 ~ 1.5 km)")
    g.add_argument("--no-shift", action="store_true", help="keep the query in its original local frame")
    args = ap.parse_args()

    bundle, hague = Path(args.bundle), Path(args.hague_dir)
    src_a, src_b, sidecar = hague / "Source A", hague / "Source B", hague / "_predamaged_sidecar"
    for d in (src_a, src_b, sidecar):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)

    gt = json.loads((bundle / GT_NAME).read_text())
    q2s = {q: s for s, q in gt["source_to_query_ids"].items()}

    # Source B = reference, unchanged
    shutil.copy2(bundle / REF_NAME, src_b / REF_NAME)
    ref = json.loads((bundle / REF_NAME).read_text())
    ref_c = world_xy(ref).mean(axis=0)

    # Source A = query
    query = json.loads((bundle / QUERY_NAME).read_text())
    q_c = world_xy(query).mean(axis=0)
    if args.no_shift:
        shift = np.zeros(2)
    else:
        shift = ref_c + np.asarray(args.offset) - q_c
    query = restore_ids_and_place(query, q2s, shift)
    (src_a / QUERY_NAME).write_text(json.dumps(query))

    # Ground truth for the aligner's error log: cand = R_crs @ original + t_crs
    qt = gt["query_transform"]
    R = np.asarray(qt["rotation"], dtype=np.float64)
    origin = np.asarray(qt["origin"], dtype=np.float64)
    trans = np.asarray(qt["translation"], dtype=np.float64)
    t_crs = trans - R @ origin + np.array([shift[0], shift[1], 0.0])
    damage_log = {std_id(r["source_id"]): (1.0 if r["anchor"] else float(r["height_scale"]))
                  for r in gt["records"]}
    (sidecar / "disaster_log.json").write_text(json.dumps({
        "R_crs": R.tolist(), "t_crs": t_crs.tolist(), "damage_log": damage_log,
        "note": "evaluation only; built from the benchmark's private ground truth",
    }))

    # Viewer layer for Steps 1-3: the candidates exactly as the model sees them
    # (rotated, shifted, damaged) - written through the pipeline's own writer so
    # it matches post_disaster_cands.json. After Step 4 the viewer swaps it for
    # the aligned variant, so the layer visibly snaps onto the index.
    import config_demo  # noqa: F401  (path/flag overrides)
    from preprocess_hague import _process_file
    from alignment import write_cands_cityjson
    # same selection rules as the pipeline in DEMO_PREDAMAGED mode (min 5 surfaces, prefer solids)
    cands = _process_file((0, str(src_a / QUERY_NAME), "cands", 5, True))
    write_cands_cityjson(cands, sidecar / "damaged_heights_only_cands.json", "EPSG:7415", None)

    # Pre-bake viewer variants
    import prebake_cityjson
    for p in (src_a / QUERY_NAME, src_b / REF_NAME, sidecar / "damaged_heights_only_cands.json"):
        prebake_cityjson.prebake_file(p)

    print(f"query placed with shift = ({shift[0]:.1f}, {shift[1]:.1f}) m; "
          f"restored {len(q2s)} ids; heights-only layer has {len(cands)} buildings")
    print(f"R_crs angle = {np.degrees(np.arctan2(R[1,0], R[0,0])):.2f} deg; t_crs = {t_crs.round(2).tolist()}")


if __name__ == "__main__":
    main()
