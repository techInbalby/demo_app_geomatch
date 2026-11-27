"""Unit tests for preprocess_hague._process_file: footprint-vs-solid key collisions.

A parent Building (LoD0 footprint, 1 surface) and its BuildingPart (LoD2 solid)
standardize to the same BAG id. By default the entry that appears LAST in the
file wins; with `prefer_larger=True` (DEMO_PREDAMAGED mode) the solid always wins.
"""
import json

import pytest

pytestmark = pytest.mark.unit

PARENT = 'NL.IMBAG.Pand.0518100000000001'
PART = 'NL.IMBAG.Pand.0518100000000001-0'
STD_ID = '0518100000000001'

_VERTS = [[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0],
          [0, 0, 1], [1, 0, 1], [1, 1, 1], [0, 1, 1]]
_FACES = [[0, 1, 2, 3], [4, 5, 6, 7], [0, 1, 5, 4], [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7]]


def _write_doc(tmp_path, order):
    objs = {
        PARENT: {'type': 'Building', 'children': [PART],
                 'geometry': [{'type': 'MultiSurface', 'lod': '0', 'boundaries': [[_FACES[0]]]}]},
        PART: {'type': 'BuildingPart', 'parents': [PARENT],
               'geometry': [{'type': 'Solid', 'lod': '2.2', 'boundaries': [[[f] for f in _FACES]]}]},
    }
    doc = {'type': 'CityJSON', 'version': '2.0', 'vertices': _VERTS,
           'CityObjects': {k: objs[k] for k in order}}
    p = tmp_path / f"doc_{'_'.join(str(i) for i in range(len(order)))}_{order[0][-2:]}.json"
    p.write_text(json.dumps(doc))
    return str(p)


def _run(path, min_surfaces, prefer_larger=None):
    import config_demo  # noqa: F401  (adds modules/ to sys.path)
    from preprocess_hague import _process_file
    args = (0, path, 'cands', min_surfaces)
    if prefer_larger is not None:
        args += (prefer_larger,)
    return _process_file(args)


def test_default_min_surfaces_drops_simple_buildings(tmp_path):
    assert _run(_write_doc(tmp_path, [PARENT, PART]), 10) == {}


def test_last_one_wins_by_default(tmp_path):
    res = _run(_write_doc(tmp_path, [PART, PARENT]), 1)          # footprint appears last
    assert len(res[STD_ID]['polygon_mesh']) == 1


@pytest.mark.parametrize('order', [[PARENT, PART], [PART, PARENT]])
def test_prefer_larger_keeps_the_solid_in_either_order(tmp_path, order):
    res = _run(_write_doc(tmp_path, order), 5, True)
    assert list(res) == [STD_ID]
    assert len(res[STD_ID]['polygon_mesh']) == 6
