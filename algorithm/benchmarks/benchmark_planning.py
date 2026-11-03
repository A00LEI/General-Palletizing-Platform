from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import statistics
import sys
import time
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALGORITHM_SRC = PROJECT_ROOT / "algorithm" / "src"
if str(ALGORITHM_SRC) not in sys.path:
    sys.path.insert(0, str(ALGORITHM_SRC))

from palletizing_algorithm import parse_plan_request, plan_order, validate_result  # noqa: E402
from palletizing_algorithm.planner import PlanningSettings  # noqa: E402


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="固定订单码垛性能与候选淘汰基准")
    parser.add_argument("--case", action="append", dest="cases", help="只运行指定案例，可重复")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--workers", type=int, default=1, choices=range(1, 5))
    parser.add_argument(
        "--unlimited",
        action="store_true",
        help="忽略案例中的时间和节点预算，运行完整质量搜索",
    )
    parser.add_argument(
        "--compaction-mode",
        choices=("adaptive", "deep", "off"),
        default="adaptive",
    )
    parser.add_argument(
        "--search-strategy",
        choices=("hybrid", "legacy"),
        default="hybrid",
    )
    parser.add_argument(
        "--diagnostics",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="收集完整淘汰原因；启用时算法固定单进程以保证计数完整",
    )
    parser.add_argument("--output", help="项目目录内的相对JSON输出路径")
    return parser.parse_args()


def _settings(base: PlanningSettings, args: argparse.Namespace) -> PlanningSettings:
    return PlanningSettings(
        support_ratio=base.support_ratio,
        beam_width=base.beam_width,
        box_gap=base.box_gap,
        worker_count=args.workers,
        full_layer_coverage_threshold=base.full_layer_coverage_threshold,
        transition_height_factor=base.transition_height_factor,
        transition_horizontal_factor=base.transition_horizontal_factor,
        vertical_approach_clearance=base.vertical_approach_clearance,
        squeeze_risk_clearance=base.squeeze_risk_clearance,
        time_limit_seconds=None if args.unlimited else base.time_limit_seconds,
        max_search_nodes=None if args.unlimited else base.max_search_nodes,
        compaction_mode=args.compaction_mode,
        collect_diagnostics=args.diagnostics,
        search_strategy=args.search_strategy,
        strict_construction_height=base.strict_construction_height,
    )


def run_case(name: str, payload: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    samples: list[dict[str, Any]] = []
    for _ in range(args.repeat):
        pallet, orders, base_settings, gripper = parse_plan_request(payload)
        started_at = time.perf_counter()
        result = plan_order(
            pallet,
            orders,
            settings=_settings(base_settings, args),
            gripper=gripper,
        )
        elapsed = time.perf_counter() - started_at
        errors = validate_result(result)
        if errors:
            raise RuntimeError("；".join(errors))
        samples.append(
            {
                "runtime_seconds": round(elapsed, 6),
                "pallet_count": result.pallet_count,
                "box_count": result.box_count,
                "termination_reason": result.termination_reason,
                "search_nodes": result.search_nodes,
                "diagnostics": result.planning_diagnostics,
            }
        )
    runtimes = [item["runtime_seconds"] for item in samples]
    return {
        "case": name,
        "repeat": args.repeat,
        "runtime_seconds": {
            "minimum": min(runtimes),
            "median": round(statistics.median(runtimes), 6),
            "maximum": max(runtimes),
        },
        "samples": samples,
    }


def _safe_output(value: str) -> Path:
    target = (PROJECT_ROOT / value).resolve()
    try:
        target.relative_to(PROJECT_ROOT)
    except ValueError as exc:
        raise ValueError("基准输出必须位于项目目录内。") from exc
    return target


def main() -> int:
    args = _arguments()
    if args.repeat <= 0:
        raise ValueError("repeat必须大于0。")
    cases_path = Path(__file__).with_name("cases.json")
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    selected = args.cases or list(cases)
    unknown = sorted(set(selected) - set(cases))
    if unknown:
        raise ValueError("未知基准案例：{}".format("、".join(unknown)))
    report = {
        "generated_at": datetime.now().astimezone().isoformat(),
        "python": sys.version,
        "workers_requested": args.workers,
        "diagnostics_enabled": args.diagnostics,
        "compaction_mode": args.compaction_mode,
        "search_strategy": args.search_strategy,
        "unlimited_search": args.unlimited,
        "cases": [run_case(name, cases[name], args) for name in selected],
    }
    rendered = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        output = _safe_output(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
        print(output)
    else:
        print(rendered)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
