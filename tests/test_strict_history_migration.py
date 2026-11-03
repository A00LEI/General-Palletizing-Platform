"""Historical positives are not relabelled into current production passes."""
from dataclasses import replace
from pathlib import Path

import pytest

from palletizing_algorithm import packing as p
from palletizing_viewer.result_adapter import packing_result_from_contract

FIXTURES=Path(__file__).parent/'fixtures/strategy_v1'


@pytest.mark.parametrize('name',[
    'normal100.json',
    'history/pallet_result09221954.json',
    'history/pallet_result09281109.json',
    'history/pallet_result09110945.json',
])
def test_historical_low_backfill_is_rejected_even_with_forged_true(name):
    original=packing_result_from_contract(FIXTURES/name)
    errors=p.validate_result(original)
    assert any('违反严格施工高度' in error for error in errors)
    forced=replace(original,strict_construction_height=True,construction_height_rule='top_ge_max_bottom_v2')
    assert p.validate_result(forced)==errors


def test_equivalent_contact_and_batch_scenes_have_real_strict_certificates():
    from strict_scenarios import contact_scene,batch_scene
    for scene in (contact_scene(),batch_scene()):
        assert scene.strict_construction_height and not p.validate_result(scene)
