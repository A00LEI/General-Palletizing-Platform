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
    "transition_height_factor": 1.2,
    "transition_horizontal_factor": 0.8,
    "gripper_length": "300",
    "gripper_width": "200",
    "gripper_clearance": "10",
    "gripper_contact_height": "50",
    "gripper_body_height": "60",
    "show_gripper": True,
    "strict_construction_height": True,
}

# Test-order generation stays internal; these are not saved UI controls.
SAMPLE_SKU_COUNT_RANGE = (3, 8)
SAMPLE_ORDER_RANGES = {
    "length": (200, 600),
    "width": (150, 500),
    "height": (120, 400),
    "quantity": (2, 12),
}




def ui_settings_path() -> Path:
    from palletizing_algorithm.environment import data_root
    return data_root() / 'runtime/config/viewer_settings.json'


def load_ui_settings(path: Optional[Union[str, Path]] = None) -> dict[str, Any]:
    result = dict(DEFAULT_UI_SETTINGS)
    source = Path(path) if path is not None else ui_settings_path()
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
