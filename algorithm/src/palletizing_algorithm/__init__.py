"""纸箱码垛算法的稳定公共接口。"""

from .analysis import LayerAnalysis, analyze_order
from .contracts import PROTOCOL_VERSION, SCHEMA_VERSION, parse_plan_request, result_to_contract
from .layer_blocks import SkuBlockSlot, SkuLayerBlock, generate_sku_layer_blocks
from .models import (
    BoxSpec,
    GripperSpec,
    MaterialMaster,
    Order,
    PackingResult,
    PalletPlan,
    PalletSpec,
    Placement,
    generate_orders,
)
from .planner import PlanningSettings, plan_order, validate_result
from .packing import recommended_worker_count
from .result_io import packing_result_from_contract as load_result

__all__ = [
    "BoxSpec",
    "GripperSpec",
    "LayerAnalysis",
    "MaterialMaster",
    "Order",
    "PackingResult",
    "PalletPlan",
    "PalletSpec",
    "Placement",
    "PlanningSettings",
    "PROTOCOL_VERSION",
    "SCHEMA_VERSION",
    "SkuBlockSlot",
    "SkuLayerBlock",
    "analyze_order",
    "generate_orders",
    "generate_sku_layer_blocks",
    "parse_plan_request",
    "plan_order",
    "result_to_contract",
    "recommended_worker_count",
    "validate_result",
    "load_result",
]
