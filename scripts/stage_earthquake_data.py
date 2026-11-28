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


def shell_volume(V, shell):
    """|signed volume| of a closed shell given as list of surfaces (each a list of rings of vertex ids)."""
    tot = 0.0
    for surf in shell:
        P = V[list(surf[0])]
        if len(P) < 3:
            continue
        A = 0.5 * np.cross(P, np.roll(P, -1, axis=0)).sum(axis=0)      # area vector (Newell)
        tot += float(A @ P[0]) / 3.0
    return abs(tot)


def collapse_buildings(query, damage_log, n, seed, force_ids=(), row_frac=0.0, merge_rows=False):
    """DEMO ONLY: exaggerate the damage on up to `n` already-damaged buildings.

    A collapse moves material, it does not create or destroy much of it, so the new
    footprint and height are tied together by (approximately) conserved volume:
        new footprint = A x old footprint,    new mean height = c x old height / A,   c in 0.55-0.9
    The footprint may only spread into FREE space: a building that shares walls with its
    neighbours spreads along the one free axis (front or rear), never into a neighbour.
    The collapse is a single 3D affine map (spread + yaw in plan, squash in z, and a horizontal
    lean proportional to height: the walls lean 10-45 degrees), so every face of every solid stays
    planar by construction and the base stays on the ground.
    Anchors (intact buildings) are never touched. Changes the benchmark - the caller records
    the ids in the sidecar and must not quote the paper's metrics for such a run.
    """
    from shapely.geometry import MultiPoint
    from shapely import affinity
    rng = np.random.default_rng(seed)
    t = np.asarray(query["transform"]["translate"], dtype=np.float64)
    sc = np.asarray(query["transform"]["scale"], dtype=np.float64)
    verts = np.asarray(query["vertices"], dtype=np.int64)

    def indices(geom):
        out = set()
        def walk(x):
            if isinstance(x, int):
                out.add(x)
            else:
                for y in x:
                    walk(y)
        walk(geom["boundaries"])
        return out

    owners, per_id, nsurf, faces, solids = {}, {}, {}, {}, {}
    for key, obj in query["CityObjects"].items():
        sid = std_id(key)
        for g in obj.get("geometry", []):
            idx = indices(g)
            per_id.setdefault(sid, set()).update(idx)
            for i in idx:
                owners.setdefault(i, set()).add(sid)
            if g.get("type") == "Solid":
                nsurf[sid] = max(nsurf.get(sid, 0), len(g["boundaries"][0]))
                faces.setdefault(sid, []).extend(list(surf[0]) for surf in g["boundaries"][0])
                solids.setdefault(sid, []).append((key, g))
    hulls = {sid: MultiPoint((verts[sorted(idx)] * sc + t)[:, :2]).convex_hull for sid, idx in per_id.items()}
    eligible = []
    for sid, idx in per_id.items():
        if damage_log.get(sid, 1.0) >= 0.999 or nsurf.get(sid, 0) < 6:
            continue
        if any(len(owners[i]) > 1 for i in idx) or hulls[sid].area < 30:
            continue
        eligible.append(sid)
    eligible.sort()
    print(f"collapse: {len(eligible)} eligible buildings (damaged, >=6 surfaces, footprint >=30 m2, own vertices)")
    order = [i for i in force_ids if i in eligible]
    rest = [i for i in eligible if i not in order]
    rng.shuffle(rest)
    order += rest


    # ---------------------------------------------------------------------------------------------
    # Rows of attached buildings fall TOGETHER (like dominoes): same lean direction / angle / height
    # factor for the whole row, every member replaced by a prism over its own footprint, so party
    # walls stay shared and nothing interpenetrates. Anchors (intact) are never part of a row.
    # ---------------------------------------------------------------------------------------------
    from shapely.ops import unary_union
    from shapely.geometry.polygon import orient
    log = {}
    row_members = set()

    def to_prism(sid, base, shift, h_top, z0):
        nonlocal verts
        ring = list(orient(base, 1.0).exterior.coords)[:-1]
        m = len(ring)
        base_xyz = np.array([[x, y, z0] for x, y in ring])
        roof_xyz = base_xyz + np.array([shift[0], shift[1], h_top])
        new_idx = np.rint((np.vstack([base_xyz, roof_xyz]) - t) / sc).astype(np.int64)
        nb = len(verts)
        verts = np.vstack([verts, new_idx])
        b_ids = list(range(nb, nb + m))
        r_ids = list(range(nb + m, nb + 2 * m))
        shell = [[b_ids[::-1]], [r_ids]]
        for i in range(m):
            j = (i + 1) % m
            shell.append([[b_ids[i], b_ids[j], r_ids[j], r_ids[i]]])
        key0, g0 = solids[sid][0]
        query["CityObjects"][key0]["geometry"] = [{"type": "Solid", "lod": g0.get("lod", "2.2"), "boundaries": [shell]}]

    if row_frac > 0:
        E = [sid for sid in per_id if damage_log.get(sid, 1.0) < 0.999 and solids.get(sid) and hulls[sid].area >= 15]
        adj = {sid: [o for o in E if o != sid and hulls[sid].distance(hulls[o]) < 0.1] for sid in E}
        seen, comps = set(), []
        for sid in E:
            if sid in seen:
                continue
            stack, comp = [sid], []
            seen.add(sid)
            while stack:
                x = stack.pop()
                comp.append(x)
                for y in adj[x]:
                    if y not in seen:
                        seen.add(y)
                        stack.append(y)
            comps.append(sorted(comp))
        # long blocks are cut into rows of 4-12 along their principal axis
        rows = []
        for comp in comps:
            if len(comp) < 3:
                continue
            cen = np.array([[hulls[x].centroid.x, hulls[x].centroid.y] for x in comp])
            ev = np.linalg.eigh(np.cov((cen - cen.mean(0)).T))[1][:, 1] if len(comp) > 2 else np.array([1.0, 0.0])
            order_ = [comp[i] for i in np.argsort((cen - cen.mean(0)) @ ev)]
            i = 0
            while i < len(order_):
                size = int(rng.integers(4, 13))
                chunk = order_[i:i + size]
                if len(chunk) >= 3:
                    rows.append(chunk)
                i += size
        rng.shuffle(rows)
        rows = rows[: int(round(row_frac * len(rows)))]
        nrows = 0
        for row in rows:
            rowset = set(row)
            info = {}
            for sid in row:
                idx = sorted(per_id[sid])
                pos = {v: i for i, v in enumerate(idx)}
                W = verts[idx] * sc + t
                z0 = float(W[:, 2].min())
                h_old = float(W[:, 2].max() - z0)
                shell0 = solids[sid][0][1]["boundaries"][0]
                vol = max(shell_volume(W, [[[pos[v] for v in surf[0]]] for surf in shell0]), 1e-6)
                info[sid] = (z0, h_old, vol)
            cen = np.array([[hulls[x].centroid.x, hulls[x].centroid.y] for x in row])
            ev = np.linalg.eigh(np.cov((cen - cen.mean(0)).T))[1]
            perp = [ev[:, 0], -ev[:, 0]]                      # front / rear of the row
            rng.shuffle(perp)
            area_row = unary_union([hulls[x] for x in row])
            near_row = [hulls[o] for o in hulls if o not in rowset and hulls[o].distance(area_row) < 25.0]
            cmat = float(rng.uniform(0.5, 0.85))
            placed = None
            for ang in [float(rng.uniform(12.0, 45.0)), 40.0, 32.0, 25.0, 18.0, 12.0, 10.0]:
                k = min(cmat, 0.9 * max(0.12, 1.0 - ang / 50.0))
                hm = float(np.mean([k * info[x][1] for x in row]))
                for dvec in perp:
                    shift = dvec * np.tan(np.radians(ang)) * hm
                    swept = unary_union([affinity.translate(hulls[x], float(shift[0]), float(shift[1])) for x in row] + [hulls[x] for x in row])
                    extra = swept.difference(area_row)
                    if all(extra.intersection(o).area < 0.3 for o in near_row):
                        placed = (ang, shift, k)
                        break
                if placed:
                    break
            if placed is None:
                continue
            ang, shift, k = placed
            if merge_rows:
                # the whole row is now ONE pile of rubble: a single prism over the union of the footprints.
                # The member with the largest footprint carries it; the other members disappear from the
                # candidate set (the index still has every one of them -> one candidate, many index buildings).
                bases = [hulls[x].simplify(0.05) for x in row]
                merged = unary_union(bases)
                opened = merged.buffer(-0.8, resolution=3).buffer(0.8, resolution=3)      # round the corners
                if opened.geom_type == "Polygon" and opened.area > 0.9 * merged.area:
                    merged = opened
                if merged.geom_type != "Polygon":
                    merged = merged.convex_hull
                merged = orient(merged.simplify(0.05), 1.0)
                areas = np.array([b.area for b in bases])
                h_mean = float(np.average([info[x][1] for x in row], weights=areas))
                vol_sum = float(sum(info[x][2] for x in row))
                z0m = float(np.mean([info[x][0] for x in row]))
                h_top = min(k * h_mean, 0.85 * vol_sum / max(merged.area, 1e-6))
                if h_top < 0.1:
                    continue
                carrier = row[int(np.argmax(areas))]
                to_prism(carrier, merged, shift, h_top, z0m)
                for x in row:
                    if x != carrier:
                        for ck in [kk for kk in query["CityObjects"] if std_id(kk) == x]:
                            del query["CityObjects"][ck]
                        hulls.pop(x, None)
                        log[x] = {"merged_into": carrier}
                        row_members.add(x)
                hulls[carrier] = unary_union([merged, affinity.translate(merged, float(shift[0]), float(shift[1]))]).convex_hull
                zf = h_top / h_mean
                damage_log[carrier] = damage_log.get(carrier, 1.0) * zf
                log[carrier] = {"area_factor": round(float(merged.area / area_row.area), 3), "height_factor": round(zf, 3),
                                "lean_deg": round(float(ang), 1), "yaw_deg": 0.0,
                                "volume_ratio": round(float(merged.area * h_top / vol_sum), 3),
                                "shape": "merged row prism", "row_size": len(row), "merged_members": sorted(row)}
                row_members.add(carrier)
            else:
                for sid in row:
                    z0, h_old, vol = info[sid]
                    base = hulls[sid].simplify(0.05)
                    h_top = min(k * h_old, 0.85 * vol / max(base.area, 1e-6))
                    if h_top < 0.1:
                        continue
                    to_prism(sid, base, shift, h_top, z0)
                    hulls[sid] = unary_union([base, affinity.translate(base, float(shift[0]), float(shift[1]))]).convex_hull
                    zf = h_top / h_old
                    damage_log[sid] = damage_log.get(sid, 1.0) * zf
                    log[sid] = {"area_factor": 1.0, "height_factor": round(zf, 3), "lean_deg": round(float(ang), 1), "yaw_deg": 0.0,
                                "volume_ratio": round(float(base.area * h_top / vol), 3), "shape": "row prism", "row_size": len(row)}
                    row_members.add(sid)
            nrows += 1
        print(f"collapse: {nrows} rows of attached buildings fell together ({len(row_members)} buildings)")

    order = [x for x in order if x not in row_members]
    skipped_nonplanar = 0
    for sid in order:
        if len(log) >= n:
            break
        pts = verts[sorted(per_id[sid])] * sc + t
        c0 = pts[:, :2].mean(axis=0)
        _, evec = np.linalg.eigh(np.cov((pts[:, :2] - c0).T))
        axes = [evec[:, 1], evec[:, 0]]
        proj = [(pts[:, :2] - c0) @ ax for ax in axes]
        L = [max(float(pr.max() - pr.min()), 1.0) for pr in proj]
        h_prist = float(np.ptp((verts[sorted(per_id[sid])] * sc + t)[:, 2])) / max(damage_log.get(sid, 1.0), 0.15)
        d_max = float(np.clip(rng.uniform(0.15, 0.40) * h_prist, 1.0, 8.0))   # debris travels ~0.15-0.4 x the pristine height (1-8 m)
        yaw0 = 0.0                                          # no pure rotation: a rotated copy of the same shape looks synthetic
        near = [hulls[o] for o in hulls if o != sid and hulls[o].distance(hulls[sid]) < 25.0]
        tol = max(0.2, 0.008 * hulls[sid].area)   # tolerate sliver overlaps from convex-hull approximation

        def free(poly, ref=None):
            # may only grow into FREE space: the area added beyond `ref` must not overlap a neighbour
            extra = poly if ref is None else poly.difference(ref)
            return all(extra.intersection(o).area < tol for o in near)

        def build(S, piv, yaw):
            th = np.radians(yaw)
            R = np.array([[np.cos(th), -np.sin(th)], [np.sin(th), np.cos(th)]])
            M = R @ S
            off = piv - M @ piv
            par = [M[0, 0], M[0, 1], M[1, 0], M[1, 1], off[0], off[1]]
            return M, off, affinity.affine_transform(hulls[sid], par)

        def scale_matrix(s1, s2):
            return s1 * np.outer(axes[0], axes[0]) + s2 * np.outer(axes[1], axes[1])

        best = None
        for k in (1.0, 0.85, 0.7, 0.55, 0.4):             # shrink the spread until it fits
            d = d_max * k
            # width AND length widen together; the one-sided variants are for buildings that share walls
            cands = [(scale_matrix(1 + 2 * d / L[0], 1 + 2 * d / L[1]), c0)]
            for i in (0, 1):
                s_i = 1 + 2 * d / L[i]
                S = scale_matrix(s_i if i == 0 else 1.0, s_i if i == 1 else 1.0)
                cands.append((S, c0))
                for end in (proj[i].min(), proj[i].max()):
                    s_one = 1 + d / L[i]
                    S1 = scale_matrix(s_one if i == 0 else 1.0, s_one if i == 1 else 1.0)
                    cands.append((S1, c0 + axes[i] * end))
            for S, piv in cands:
                for yaw in (0.0,):
                    M, off, grown = build(S, piv, yaw)
                    gain = grown.area / hulls[sid].area
                    if gain >= 1.08 and gain <= 3.0 and free(grown, hulls[sid]):
                        best = (float(gain), M, off, grown, float(yaw))
                        break
                if best:
                    break
            if best:
                break
        if best is None:            # no free room at all: collapse in place (squash + lean)
            best = (1.0, np.eye(2), np.zeros(2), hulls[sid], 0.0)
        area_f, M2, off2, grown, yaw_used = best
        hulls_before = hulls[sid]
        hulls[sid] = grown

        idx = sorted(per_id[sid])
        pos = {v: i for i, v in enumerate(idx)}
        w0 = verts[idx] * sc + t
        w = w0.copy()
        z0 = w[:, 2].min()
        h_old = float(w[:, 2].max() - z0)
        # The whole collapse is ONE 3D affine map (spread/yaw in plan, squash in z, horizontal lean
        # proportional to height). An affine map sends every plane to a plane, so every face of the
        # solid stays planar by construction, and the base stays on the ground.
        #   volume: det = area_f x k = cmat <= 0.9  -> the volume only SHRINKS (collapse into itself)
        cmat = float(rng.uniform(0.55, 0.9))
        k0 = cmat / area_f                                  # height factor from the volume alone
        # a building that leans must also get much LOWER, otherwise it is just a slanted tower:
        # the steeper the lean the lower it ends up (10 deg -> <= 0.65, 30 deg -> <= 0.36, 45 deg -> ~ on its side)
        def k_for(ang):
            return min(k0, 0.9 * max(0.12, 1.0 - ang / 50.0))
        # lean: the roof is displaced horizontally by tan(angle) x new height, in a direction
        # (front/rear/side) where it does not push into a neighbour
        from shapely.ops import unary_union
        lean = None
        dirs = [axes[0], -axes[0], axes[1], -axes[1]]
        rng.shuffle(dirs)
        for ang in [float(rng.uniform(10.0, 45.0))] + [45.0, 35.0, 28.0, 22.0, 16.0, 12.0, 10.0]:
            k = k_for(ang)
            h_top = k * h_old
            for dvec in dirs:
                shift = dvec * np.tan(np.radians(ang)) * h_top
                top = affinity.translate(grown, float(shift[0]), float(shift[1]))
                if free(unary_union([grown, top]).convex_hull, grown):
                    lean = (ang, shift, k)
                    break
            if lean:
                break
        if lean is None:                                    # nowhere to lean: leave this building as it is
            hulls[sid] = hulls_before
            skipped_nonplanar += 1
            continue
        ang, shift, k = lean
        cmat = float(area_f * k)                            # actual volume ratio (<= the drawn one)
        simplified = False
        if k <= 0.6 and solids.get(sid):
            # A building squashed this much does not keep its original detail: replace the solid by a
            # rounded bounding prism (footprint = rounded hull of the spread footprint, flat roof pushed
            # sideways by the lean). Sides are parallelograms and the roof is flat, so all faces are planar.
            from shapely.geometry.polygon import orient
            vol_old = max(shell_volume(w0, [[[pos[v] for v in surf[0]]] for surf in solids[sid][0][1]["boundaries"][0]]), 1e-6)
            base = None
            for rr in (min(1.5, 0.15 * grown.area ** 0.5), 0.8, 0.4, 0.0):
                cand = grown.buffer(rr, resolution=3) if rr > 0 else grown
                if free(unary_union([cand, affinity.translate(cand, float(shift[0]), float(shift[1]))]).convex_hull, grown):
                    base = cand
                    break
            if base is not None:
                base = orient(base.simplify(0.05), 1.0)
                h_top = k * h_old
                h_top = min(h_top, 0.85 * vol_old / max(base.area, 1e-6))   # volume only shrinks
                if h_top < 0.1:                      # hardly any material: keep the affine collapse instead
                    base = None
            if base is not None:
                ring = list(base.exterior.coords)[:-1]
                m = len(ring)
                base_xyz = np.array([[x, y, z0] for x, y in ring])
                roof_xyz = base_xyz + np.array([shift[0], shift[1], 0.0]) + np.array([0.0, 0.0, h_top])
                new_idx = np.rint((np.vstack([base_xyz, roof_xyz]) - t) / sc).astype(np.int64)
                nb = len(verts)
                verts = np.vstack([verts, new_idx])
                b_ids = list(range(nb, nb + m))
                r_ids = list(range(nb + m, nb + 2 * m))
                shell = [[b_ids[::-1]], [r_ids]]                         # floor (down), roof (up)
                for i in range(m):
                    j = (i + 1) % m
                    shell.append([[b_ids[i], b_ids[j], r_ids[j], r_ids[i]]])  # outward for a CCW base
                key0, g0 = solids[sid][0]
                query["CityObjects"][key0]["geometry"] = [{"type": "Solid", "lod": g0.get("lod", "2.2"), "boundaries": [shell]}]
                zf_eff = h_top / h_old
                cmat = float(base.area * h_top / vol_old)
                simplified = True
        if simplified:
            damage_log[sid] = damage_log.get(sid, 1.0) * zf_eff
            log[sid] = {"area_factor": round(float(base.area / max(hulls_before.area, 1e-6)), 3), "height_factor": round(zf_eff, 3),
                        "lean_deg": round(float(ang), 1), "yaw_deg": round(yaw_used, 1), "volume_ratio": round(cmat, 3),
                        "shape": "rounded bounding prism"}
            continue
        w[:, :2] = w[:, :2] @ M2.T + off2
        dz = w[:, 2] - z0
        w[:, :2] += np.outer(dz / max(h_old, 1e-6), shift)
        w[:, 2] = z0 + dz * k
        zf_eff = k
        tan_eff = np.tan(np.radians(ang))
        # safeguard: every face must still be planar (<= 2 cm)
        ok = True
        for ring in faces.get(sid, []):
            P = w[[pos[v] for v in ring]]
            if len(P) >= 4 and np.abs((P - P.mean(0)) @ np.linalg.svd(P - P.mean(0))[2][2]).max() > 0.02:
                ok = False
                break
        if not ok:
            hulls[sid] = hulls_before
            skipped_nonplanar += 1
            continue
        verts[idx] = np.rint((w - t) / sc).astype(np.int64)
        damage_log[sid] = damage_log.get(sid, 1.0) * zf_eff
        log[sid] = {"area_factor": round(float(area_f), 3), "height_factor": round(zf_eff, 3),
                    "lean_deg": round(float(ang), 1), "yaw_deg": round(yaw_used, 1), "volume_ratio": round(float(cmat), 3)}
    print(f"collapse: {skipped_nonplanar} buildings left untouched (no free direction to lean into)")
    query["vertices"] = verts.tolist()
    for obj in query["CityObjects"].values():      # extents are stale now
        obj.pop("geographicalExtent", None)
    query.get("metadata", {}).pop("geographicalExtent", None)
    return log

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, help="dir with the benchmark CityJSON files")
    ap.add_argument("--hague-dir", required=True, help='e.g. "data/RawCitiesData/The Hague"')
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--offset", nargs=2, type=float, metavar=("DX", "DY"), default=[1100.0, -1000.0],
                   help="metres between reference centroid and query centroid (default 1100 -1000 ~ 1.5 km)")
    g.add_argument("--no-shift", action="store_true", help="keep the query in its original local frame")
    ap.add_argument("--collapse", type=int, default=0, metavar="N",
                    help="DEMO ONLY: additionally squash+spread N damaged buildings so collapse is clearly visible "
                         "(changes the benchmark; do not quote the paper's metrics for such a run)")
    ap.add_argument("--out-query-name", default=QUERY_NAME, help="file name of the staged query in Source A")
    ap.add_argument("--collapse-rows", type=float, default=0.0, metavar="FRAC",
                    help="fraction (0-1) of rows of attached buildings that fall together")
    ap.add_argument("--merge-rows", action="store_true",
                    help="with --collapse-rows: a fallen row becomes ONE candidate (pile of rubble); the sidecar records the merged index ids")
    ap.add_argument("--collapse-seed", type=int, default=7)
    ap.add_argument("--collapse-force", nargs="*", default=[], help="building ids that must be included")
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
    damage_log = {std_id(r["source_id"]): (1.0 if r["anchor"] else float(r["height_scale"]))
                  for r in gt["records"]}
    collapsed = {}
    if args.collapse:
        collapsed = collapse_buildings(query, damage_log, args.collapse, args.collapse_seed, args.collapse_force, args.collapse_rows, args.merge_rows)
        print(f"DEMO-ONLY extra collapse applied to {len(collapsed)} buildings")
    (src_a / args.out_query_name).write_text(json.dumps(query))

    # Ground truth for the aligner's error log: cand = R_crs @ original + t_crs
    qt = gt["query_transform"]
    R = np.asarray(qt["rotation"], dtype=np.float64)
    origin = np.asarray(qt["origin"], dtype=np.float64)
    trans = np.asarray(qt["translation"], dtype=np.float64)
    t_crs = trans - R @ origin + np.array([shift[0], shift[1], 0.0])
    (sidecar / "disaster_log.json").write_text(json.dumps({
        "R_crs": R.tolist(), "t_crs": t_crs.tolist(), "damage_log": damage_log,
        "note": "evaluation only; built from the benchmark's private ground truth"
                + ("; DEMO-ONLY extra collapse applied to the buildings in `collapsed`" if collapsed else ""),
        "collapsed": collapsed,
        "merged": {k: v["merged_members"] for k, v in collapsed.items() if v.get("merged_members")},
    }))

    # Viewer layer for Steps 1-3: the candidates exactly as the model sees them
    # (rotated, shifted, damaged) - written through the pipeline's own writer so
    # it matches post_disaster_cands.json. After Step 4 the viewer swaps it for
    # the aligned variant, so the layer visibly snaps onto the index.
    import config_demo  # noqa: F401  (path/flag overrides)
    from preprocess_hague import _process_file
    from alignment import write_cands_cityjson
    # same selection rules as the pipeline in DEMO_PREDAMAGED mode (min 5 surfaces, prefer solids)
    cands = _process_file((0, str(src_a / args.out_query_name), "cands", 5, True))
    write_cands_cityjson(cands, sidecar / "damaged_heights_only_cands.json", "EPSG:7415", None)

    # Pre-bake viewer variants
    import prebake_cityjson
    for p in (src_a / args.out_query_name, src_b / REF_NAME, sidecar / "damaged_heights_only_cands.json"):
        prebake_cityjson.prebake_file(p)

    print(f"query placed with shift = ({shift[0]:.1f}, {shift[1]:.1f}) m; "
          f"restored {len(q2s)} ids; heights-only layer has {len(cands)} buildings")
    print(f"R_crs angle = {np.degrees(np.arctan2(R[1,0], R[0,0])):.2f} deg; t_crs = {t_crs.round(2).tolist()}")


if __name__ == "__main__":
    main()
