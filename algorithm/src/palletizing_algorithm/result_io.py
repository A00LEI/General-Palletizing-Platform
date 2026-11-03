from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Union

from .models import (
    GripperSpec,
    Order,
    PackingResult,
    PalletPlan,
    PalletSpec,
    Placement,
)


def packing_result_from_contract(source: Union[Mapping[str, Any], str, Path]) -> PackingResult:
    """读取标准schema 1.0结果，供独立重放与Viewer回放。"""
    if isinstance(source, (str, Path)):
        payload = json.loads(Path(source).read_text(encoding="utf-8"))
    else:
        payload = dict(source)
    if str(payload.get("schema_version")) != "1.0":
        raise ValueError("仅支持schema_version=1.0的结果。")
    pallet_data = payload["pallet"]
    pallet = PalletSpec(
        float(pallet_data["length"]),
        float(pallet_data["width"]),
        float(pallet_data["max_height"]),
    )
    orders = [
        Order(
            str(item["order_id"]),
            float(item["length"]),
            float(item["width"]),
            float(item["height"]),
            int(item["quantity"]),
        )
        for item in payload.get("orders", [])
    ]
    settings = payload.get("settings", {})
    gripper_data = settings.get("gripper", {})
    gripper = GripperSpec(
        float(gripper_data.get("length", 500.0)),
        float(gripper_data.get("width", 400.0)),
        float(gripper_data.get("horizontal_clearance", 10.0)),
        float(gripper_data.get("suction_cup_extension", 50.0)),
        float(gripper_data.get("model_height", 60.0)),
        gripper_data.get("geometry_mode", "fixed"),
    )
    plans = []
    for pallet_payload in payload.get("pallets", []):
        placements = []
        for item in pallet_payload.get("placements", []):
            origin = item["origin"]
            size = item["size"]
            placements.append(
                Placement(
                    pallet_id=int(pallet_payload["pallet_id"]),
                    sequence=int(item["sequence"]),
                    order_id=str(item["order_id"]),
                    box_index=int(item["box_index"]),
                    x=float(origin[0]),
                    y=float(origin[1]),
                    z=float(origin[2]),
                    length=float(size[0]),
                    width=float(size[1]),
                    height=float(size[2]),
                    rotation_z_deg=int(item["rotation_z_deg"]),
                    support_ratio=float(item["support_ratio"]),
                    interlock_score=float(item.get("interlock_score", 0.0)),
                    robot_access_risk=float(item.get("robot_access_risk", 0.0)),
                    load_path_support_ratio=float(item.get("load_path_support_ratio", 1.0)),
                    transition_pose_value=tuple(float(value) for value in item["transition_pose"]),
                )
            )
        plans.append(PalletPlan(int(pallet_payload["pallet_id"]), placements))
    termination = payload.get("termination", {})
    height_metadata = {}
    if "construction_height_rule" in PackingResult.__dataclass_fields__:
        height_metadata["construction_height_rule"] = str(settings.get(
            "construction_height_rule", "bottom_ge_highest_top_bottom_v1"))
    if "quality_metadata" in PackingResult.__dataclass_fields__:
        height_metadata["quality_metadata"] = payload.get("quality")
    return PackingResult(
        pallet=pallet,
        orders=orders,
        pallets=plans,
        support_ratio_threshold=float(settings.get("support_ratio_threshold", 0.9)),
        beam_width=int(settings.get("beam_width", 12)),
        box_gap=float(settings.get("box_gap", 10.0)),
        gripper=gripper,
        worker_count=int(settings.get("worker_count", 1)),
        runtime_seconds=float(termination.get("runtime_seconds", payload.get("metrics", {}).get("runtime_seconds", 0.0))),
        full_layer_coverage_threshold=float(settings.get("full_layer_coverage_threshold", 0.9)),
        transition_height_factor=float(settings.get("transition_height_factor", 1.2)),
        transition_horizontal_factor=float(settings.get("transition_horizontal_factor", 0.8)),
        vertical_approach_clearance=float(settings.get("vertical_approach_clearance", 30.0)),
        squeeze_risk_clearance=float(settings.get("squeeze_risk_clearance", 30.0)),
        time_limit_seconds=settings.get("time_limit_seconds"),
        max_search_nodes=settings.get("max_search_nodes"),
        search_nodes=int(termination.get("search_nodes", 0)),
        termination_reason=str(termination.get("reason", "completed")),
        sku_layer_analysis=list(payload.get("sku_layer_analysis", [])),
        fulfillment_breakdown=payload.get("fulfillment"),
        compaction_mode=str(settings.get("compaction_mode", "adaptive")),
        planning_diagnostics=payload.get("diagnostics"),
        search_strategy=str(settings.get("search_strategy", "hybrid")),
        strict_construction_height=settings.get("strict_construction_height", False),
        **height_metadata,
    )
