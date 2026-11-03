from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from palletizing_algorithm import (
    GripperSpec,
    Order,
    PalletSpec,
    PlanningSettings,
    plan_order,
    validate_result,
)


@pytest.mark.parametrize(
    ("pallet", "orders"),
    [
        (PalletSpec(800, 600, 1200), [Order("TAIL", 260, 180, 150, 7)]),
        (
            PalletSpec(900, 700, 1400),
            [Order("A", 300, 200, 180, 5), Order("B", 220, 180, 140, 4)],
        ),
        (
            PalletSpec(1000, 800, 1500),
            [Order("WIDE", 420, 190, 160, 6), Order("SMALL", 200, 160, 120, 5)],
        ),
    ],
)
def test_hybrid_quality_gate_against_legacy(pallet, orders) -> None:
    common = dict(
        worker_count=1,
        compaction_mode="adaptive",
    )
    legacy = plan_order(
        pallet,
        orders,
        settings=PlanningSettings(search_strategy="legacy", **common),
        gripper=GripperSpec(160, 130, 5, 30, 40),
    )
    hybrid = plan_order(
        pallet,
        orders,
        settings=PlanningSettings(search_strategy="hybrid", **common),
        gripper=GripperSpec(160, 130, 5, 30, 40),
    )

    assert validate_result(legacy) == []
    assert validate_result(hybrid) == []
    assert legacy.search_strategy == "legacy"
    assert hybrid.search_strategy == "hybrid"
    assert hybrid.box_count == legacy.box_count == sum(item.quantity for item in orders)
    assert hybrid.pallet_count <= legacy.pallet_count


def test_frozen_legacy_manifest_matches_fixed_case_inputs() -> None:
    benchmark_root = Path(__file__).resolve().parents[1] / "algorithm" / "benchmarks"
    cases = json.loads((benchmark_root / "cases.json").read_text(encoding="utf-8"))
    baseline = json.loads(
        (benchmark_root / "legacy_baseline.json").read_text(encoding="utf-8")
    )["cases"]

    assert set(baseline) == set(cases)
    for name, payload in cases.items():
        digest = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        assert baseline[name]["input_sha256"] == digest
