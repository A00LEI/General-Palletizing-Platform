from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from typing import Any, Mapping, Optional

from .models import GripperSpec, Order, PackingResult, PalletSpec
from .planner import PlanningSettings


SCHEMA_VERSION = "1.0"
PROTOCOL_VERSION = 3


def parse_plan_request(
    payload: Mapping[str, Any],
) -> tuple[PalletSpec, list[Order], PlanningSettings, GripperSpec]:
    pallet_data = _mapping(payload.get("pallet"), "pallet")
    carton_data = payload.get("cartons", payload.get("orders"))
    if not isinstance(carton_data, list) or not carton_data:
        raise ValueError("请求必须包含非空cartons数组。")
    settings_data = _mapping(payload.get("settings", {}), "settings")
    gripper_data = _mapping(payload.get("gripper", settings_data.get("gripper", {})), "gripper")
    pallet = PalletSpec(
        length=_number(pallet_data, "length_mm", "length", default=1200.0),
        width=_number(pallet_data, "width_mm", "width", default=1000.0),
        max_height=_number(pallet_data, "max_height_mm", "max_height", default=1800.0),
    )
    orders = [
        Order(
            order_id=str(item.get("sku", item.get("order_id", ""))).strip(),
            length=_number(item, "length_mm", "length"),
            width=_number(item, "width_mm", "width"),
            height=_number(item, "height_mm", "height"),
            quantity=_integer(item.get("quantity"), "quantity"),
        )
        for item in (_mapping(value, "cartons[]") for value in carton_data)
    ]
    settings = PlanningSettings(
        support_ratio=float(settings_data.get("support_ratio", settings_data.get("support_ratio_min", 0.9))),
        beam_width=int(settings_data.get("beam_width", 12)),
        box_gap=float(settings_data.get("box_gap", settings_data.get("box_gap_mm", 10.0))),
        worker_count=int(settings_data.get("worker_count", PlanningSettings().worker_count)),
        full_layer_coverage_threshold=float(settings_data.get("full_layer_coverage_threshold", 0.9)),
        transition_height_factor=float(settings_data.get("transition_height_factor", 1.2)),
        transition_horizontal_factor=float(settings_data.get("transition_horizontal_factor", 0.8)),
        vertical_approach_clearance=float(settings_data.get("vertical_approach_clearance", settings_data.get("vertical_approach_clearance_mm", 30.0))),
        squeeze_risk_clearance=float(settings_data.get("squeeze_risk_clearance", settings_data.get("squeeze_risk_clearance_mm", 30.0))),
        time_limit_seconds=_optional_float(settings_data.get("time_limit_seconds")),
        max_search_nodes=_optional_int(settings_data.get("max_search_nodes")),
        compaction_mode=str(settings_data.get("compaction_mode", "adaptive")),
        collect_diagnostics=_boolean(
            settings_data.get("collect_diagnostics", False),
            "collect_diagnostics",
        ),
        search_strategy=str(settings_data.get("search_strategy", "hybrid")),
        strict_construction_height=_boolean(
            settings_data.get("strict_construction_height", True),
            "strict_construction_height",
        ),
    )
    gripper = GripperSpec(
        length=float(gripper_data.get("length_mm", gripper_data.get("length", 500.0))),
        width=float(gripper_data.get("width_mm", gripper_data.get("width", 400.0))),
        clearance=float(gripper_data.get("horizontal_clearance_mm", gripper_data.get("horizontal_clearance", 10.0))),
        contact_height=float(gripper_data.get("contact_height_mm", gripper_data.get("suction_cup_extension", 50.0))),
        body_height=float(gripper_data.get("body_height_mm", gripper_data.get("model_height", 60.0))),
        geometry_mode=gripper_data.get("geometry_mode", "fixed"),
    )
    return pallet, orders, settings, gripper


def result_to_contract(
    result: PackingResult,
    *,
    request_id: Optional[str] = None,
    task_id: Optional[str] = None,
) -> dict[str, Any]:
    payload = result.to_dict()
    payload["schema_version"] = SCHEMA_VERSION
    payload.setdefault("termination", {})["runtime_seconds"] = round(
        result.runtime_seconds, 6
    )
    if request_id is not None:
        payload["request_id"] = request_id
    if task_id is not None:
        payload["task_id"] = task_id
    execution = payload.get("coordinate_system", {}).get("execution_pose", {})
    execution.pop("compatibility_alias", None)
    for pallet in payload.get("pallets", []):
        for placement in pallet.get("placements", []):
            placement.pop("suction_pose", None)
    return payload


def request_digest(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def settings_to_dict(settings: PlanningSettings) -> dict[str, Any]:
    return asdict(settings)


def _mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name}必须是JSON对象。")
    return value


def _number(
    payload: Mapping[str, Any],
    primary: str,
    legacy: str,
    *,
    default: Optional[float] = None,
) -> float:
    value = payload.get(primary, payload.get(legacy, default))
    if value is None:
        raise ValueError(f"缺少字段{primary}。")
    return float(value)


def _integer(value: object, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name}必须是正整数。")
    number = int(value)  # type: ignore[arg-type]
    if float(value) != number or number <= 0:  # type: ignore[arg-type]
        raise ValueError(f"{name}必须是正整数。")
    return number


def _optional_float(value: object) -> Optional[float]:
    return None if value is None else float(value)


def _optional_int(value: object) -> Optional[int]:
    return None if value is None else int(value)


def _boolean(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{name}必须是布尔值。")
    return value
