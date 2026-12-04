from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Union


DEFAULT_UI_SETTINGS: dict[str, Any] = {
    "pallet_length": "1300",
    "pallet_width": "1100",
    "pallet_height": "1500",
    "box_gap": "10",
    "support_ratio": 0.9,
    "layer_threshold": 0.9,
    "time_limit": 0,
    "node_limit": 0,
    "squeeze_risk_clearance": 30,
    "transition_height_factor": 1.2,
    "transition_horizontal_factor": 0.8,
    "gripper_length": "300",
    "gripper_geometry_mode": "fixed",
    "gripper_width": "200",
    "gripper_clearance": "10",
    "gripper_contact_height": "50",
    "gripper_body_height": "60",
    "show_gripper": True,
    "strict_construction_height": True,
}


def ui_settings_path() -> Path:
    if getattr(sys, 'frozen', False):
        from palletizing_runtime import runtime_root
        return runtime_root() / 'config/viewer_settings.json'
    # Both source checkout and bundled .runtime live below the deployment root.
    for parent in Path(__file__).resolve().parents:
        if (parent / "algorithm/service_config.json").is_file():
            return parent / "viewer/ui_settings.json"
    return Path.home() / ".palletizing_viewer.json"


def load_ui_settings(path: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    result = dict(DEFAULT_UI_SETTINGS)
    source = Path(path) if path is not None else ui_settings_path()
    if path is None and not source.is_file() and not getattr(sys, 'frozen', False):
        source = Path.home() / ".palletizing_viewer.json"  # Read-only legacy migration.
    if not source.is_file():
        return result
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return result
    if isinstance(payload, dict):
        for key in result:
            if key in payload:
                if key == "strict_construction_height":
                    continue
                result[key] = payload[key]
    return result


def save_ui_settings(
    settings: Mapping[str, Any], path: Optional[Union[str, Path]] = None
) -> Path:
    """原子保存Viewer设置，避免异常退出留下不完整JSON。"""
    target = (
        Path(path) if path is not None else ui_settings_path()
    ).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {key: settings.get(key, default) for key, default in DEFAULT_UI_SETTINGS.items()}
    payload["strict_construction_height"] = True
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.stem}.", suffix=".tmp", dir=str(target.parent)
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)
    return target
