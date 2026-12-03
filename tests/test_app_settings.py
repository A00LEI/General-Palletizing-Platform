from __future__ import annotations

import json

from palletizing_viewer.settings import (
    DEFAULT_UI_SETTINGS,
    load_ui_settings,
    save_ui_settings,
)
from palletizing_viewer.planning import PlanningConfig


def test_viewer_defaults_match_factory_test_dimensions() -> None:
    assert DEFAULT_UI_SETTINGS["pallet_length"] == "1300"
    assert DEFAULT_UI_SETTINGS["pallet_width"] == "1100"
    assert DEFAULT_UI_SETTINGS["pallet_height"] == "1500"
    assert DEFAULT_UI_SETTINGS["gripper_length"] == "300"
    assert DEFAULT_UI_SETTINGS["gripper_width"] == "200"

    config = PlanningConfig()
    assert (
        config.pallet.length,
        config.pallet.width,
        config.pallet.max_height,
    ) == (1300, 1100, 1500)
    assert (config.gripper.length, config.gripper.width) == (300, 200)
    assert config.squeeze_risk_clearance == 30.0
    assert config.vertical_approach_clearance == 30.0
    assert config.max_search_nodes is None


def test_missing_viewer_settings_use_defaults(tmp_path) -> None:
    assert load_ui_settings(tmp_path / "missing.json") == DEFAULT_UI_SETTINGS


def test_viewer_settings_round_trip_is_atomic(tmp_path) -> None:
    path = tmp_path / "viewer_settings.json"
    settings = dict(DEFAULT_UI_SETTINGS)
    settings.update({"pallet_length": "1300", "box_gap": "15", "show_gripper": False})

    assert save_ui_settings(settings, path) == path.resolve()
    assert load_ui_settings(path) == settings
    assert not list(tmp_path.glob("*.tmp"))


def test_invalid_json_falls_back_to_defaults(tmp_path) -> None:
    path = tmp_path / "viewer_settings.json"
    path.write_text(json.dumps(["invalid-root"]), encoding="utf-8")
    assert load_ui_settings(path) == DEFAULT_UI_SETTINGS


def test_legacy_settings_merge_new_parameter_defaults(tmp_path) -> None:
    path = tmp_path / "legacy.json"
    path.write_text('{"box_gap":"15","gripper_width":"250"}', encoding="utf-8")
    loaded = load_ui_settings(path)
    assert loaded["box_gap"] == "15"
    assert loaded["gripper_width"] == "250"
    assert loaded["transition_height_factor"] == 1.2
    assert loaded["transition_horizontal_factor"] == .8
    assert loaded["time_limit"] == 0


def test_hidden_planning_settings_are_not_loaded_or_saved(tmp_path) -> None:
    path = tmp_path / "legacy_hidden.json"
    hidden = dict(node_limit=100, squeeze_risk_clearance=12, vertical_approach_clearance=8)
    path.write_text(json.dumps(dict(box_gap="17", **hidden)), encoding="utf-8")
    loaded = load_ui_settings(path)
    assert loaded["box_gap"] == "17"
    assert hidden.keys().isdisjoint(loaded)
    save_ui_settings(dict(loaded, **hidden), path)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["box_gap"] == "17"
    assert hidden.keys().isdisjoint(saved)


def test_default_path_does_not_import_other_app_settings(tmp_path, monkeypatch) -> None:
    from pathlib import Path
    import palletizing_viewer.settings as settings
    legacy = tmp_path / ".palletizing_viewer.json"
    legacy.write_text('{"box_gap":"17"}', encoding="utf-8")
    target = tmp_path / "project/viewer/ui_settings.json"
    monkeypatch.setattr(settings, "ui_settings_path", lambda: target)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    loaded = settings.load_ui_settings()
    assert loaded["box_gap"] == DEFAULT_UI_SETTINGS["box_gap"]
    settings.save_ui_settings(loaded)
    assert target.is_file()
    assert legacy.read_text() == '{"box_gap":"17"}'
