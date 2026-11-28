"""/api/building/single must show the 3D solid, not the flat LoD0 parent, when both share an id."""
import pytest

pytestmark = pytest.mark.unit


def test_prefers_solid_part_over_flat_parent():
    from building_api.routes import _find_object_id_for_building
    objs = {
        'NL.IMBAG.Pand.0518100000000001': {
            'type': 'Building',
            'geometry': [{'type': 'MultiSurface', 'lod': '0', 'boundaries': [[[0, 1, 2, 3]]]}]},
        'NL.IMBAG.Pand.0518100000000001-0': {
            'type': 'BuildingPart',
            'geometry': [{'type': 'Solid', 'lod': '2.2', 'boundaries': [[[[0, 1, 2, 3]]] * 6]}]},
    }
    assert _find_object_id_for_building(objs, '0518100000000001', '0518100000000001') == 'NL.IMBAG.Pand.0518100000000001-0'


def test_single_match_unchanged():
    from building_api.routes import _find_object_id_for_building
    objs = {'bag_0518100000000002': {'geometry': []}}
    assert _find_object_id_for_building(objs, '0518100000000002', '0518100000000002') == 'bag_0518100000000002'
