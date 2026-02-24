from __future__ import annotations

import json
from pathlib import Path
from typing import Any

DEFAULT_CONFIG: dict[str, Any] = {
    "preview": False,
    "failsafe": True,
    "region": {
        "left": 200,
        "top": 150,
        "width": 1000,
        "height": 700,
    },
    "targets": [
        {
            "name": "metin_example",
            "files": ["templates/targets/metin_example.png"],
            "threshold": 0.87,
        },
        {
            "name": "mob_example",
            "files": ["templates/targets/mob_example.png"],
            "threshold": 0.85,
        },
    ],
    "detection": {
        "hold_target_timeout_s": 1.4,
        "lock_target_enabled": True,
        "strict_lock_target": True,
        "prefer_center_target": True,
        "lock_lost_timeout_s": 2.0,
        "lock_switch_grace_s": 0.20,
        "lock_reacquire_radius_px": 150.0,
        "lock_far_switch_delta_px": 120.0,
        "click_marker_ttl_s": 1.1,
        "click_marker_max": 30,
        "fps_log_interval_s": 1.0,
        "target_fps": 0.0,
        "loop_sleep_s": 0.005,
        "active_targets": [],
        "active_items": [],
        "show_only_best": False,
    },
    "combat": {
        "attack_key": "space",
        "attack_interval_s": 0.25,
        "skill_keys": ["1", "2", "3"],
        "skill_interval_s": 3.0,
        "skill_press_count": 2,
        "skill_press_hold_s": 0.05,
        "skill_press_gap_s": 0.04,
        "skill_use_key_down_up": True,
        "click_target_interval_s": 0.45,
        "click_button": "left",
        "click_target_offset_x_px": 0,
        "click_target_offset_y_px": 3,
        "click_on_lock_acquire": False,
        "click_min_stable_frames": 2,
        "click_stability_radius_px": 90.0,
        "click_prediction_enabled": False,
        "click_prediction_lead_s": 0.0,
        "click_prediction_max_px": 0.0,
        "click_prediction_center_limit_px": 170.0,
        "click_reaim_before_press": True,
        "click_move_settle_s": 0.04,
        "center_tolerance_px": 110,
    },
    "navigation": {
        "search_forward_key": "w",
        "search_forward_continuous": True,
        "search_forward_interval_s": 0.55,
        "search_forward_hold_s": 0.22,
        "search_scan_after_s": 3.5,
        "search_scan_full_turn_before_move": True,
        "search_scan_full_rotation_px": 900.0,
        "search_scan_speed_multiplier": 1.8,
        "search_zoom_out_enabled": True,
        "search_zoom_step": -10,
        "search_zoom_interval_s": 0.35,
        "search_rotate_enabled": True,
        "search_rotate_button": "right",
        "search_rotate_dx_px": 36,
        "search_rotate_dy_px": 0,
        "search_rotate_interval_s": 0.60,
        "search_rotate_hold_s": 0.08,
        "search_rotate_alternate": False,
    },
    "simple_bot": {
        "forward_key": "w",
        "backward_key": "s",
        "move_hold_s": 0.60,
        "move_pause_s": 0.08,
        "lost_target_timeout_s": 0.45,
        "click_on_detect": True,
        "preview": False,
    },
    "minimap": {
        "enabled": False,
        "region": {
            "left": 0,
            "top": 0,
            "width": 0,
            "height": 0,
        },
        "player_hsv_low": [75, 80, 110],
        "player_hsv_high": [115, 255, 255],
        "player_min_area_px": 6.0,
        "player_max_area_px": 420.0,
        "lost_timeout_s": 1.8,
        "stuck_check_interval_s": 0.8,
        "stuck_distance_px": 2.5,
        "stuck_timeout_s": 3.2,
        "disable_stuck_during_engage": True,
        "turnaround_cooldown_s": 2.0,
        "turnaround_no_target_grace_s": 1.2,
        "recover_freeze_s": 1.8,
        "turnaround_rotate_dx_px": 130,
        "turnaround_rotate_dy_px": 0,
        "turnaround_rotate_hold_s": 0.10,
        "turnaround_forward_s": 1.1,
        "turnaround_button": "right",
        "enforce_farm_area": False,
        "restrict_to_proximity_region": True,
        "fallback_target_max_distance_px": 260.0,
    },
    "anti_stuck": {
        "enabled": False,
        "mode": "frame_motion",
        "check_interval_s": 0.35,
        "diff_threshold": 2.2,
        "stuck_timeout_s": 2.4,
        "arm_after_move_s": 0.9,
    },
    "proximity_combat": {
        "enabled": False,
        "region": {
            "left": 0,
            "top": 0,
            "width": 0,
            "height": 0,
        },
        "trigger_min_matches": 1,
        "hold_key": "space",
        "only_with_movement": True,
        "release_delay_s": 0.35,
        "orbit_enabled": True,
        "orbit_keys": ["w", "a", "s", "d"],
        "orbit_interval_s": 0.22,
        "orbit_hold_s": 0.08,
    },
    "auto_respawn": {
        "enabled": False,
        "file": "",
        "threshold": 0.82,
        "click_delay_s": 0.40,
        "post_respawn_pause_s": 1.60,
        "click_button": "left",
        "click_hold_s": 0.04,
        "click_offset_x_px": 0,
        "click_offset_y_px": 0,
    },
    "player_anchor": {
        "enabled": False,
        "file": "",
        "threshold": 0.80,
        "scan_delay_s": 6.0,
        "scan_max_duration_s": 20.0,
        "scan_threshold_relax": 0.10,
        "scan_rotate_interval_s": 0.16,
        "scan_rotate_dx_px": 85,
        "scan_rotate_hold_s": 0.03,
        "resume_farm_pause_s": 1.2,
        "multiscale_enabled": True,
        "click_interval_s": 6.0,
        "click_button": "left",
        "click_hold_s": 0.04,
        "click_offset_x_px": 0,
        "click_offset_y_px": 0,
        "move_settle_s": 0.04,
        "keep_visible_enabled": False,
        "keep_visible_missing_after_s": 0.25,
        "keep_visible_rotate_interval_s": 0.18,
        "keep_visible_rotate_dx_px": 42,
        "keep_visible_rotate_dy_px": 20,
        "keep_visible_rotate_hold_s": 0.08,
        "keep_visible_vertical_flip_every": 2,
        "keep_visible_track_enabled": True,
        "keep_visible_track_interval_s": 0.12,
        "keep_visible_target_x_ratio": 0.50,
        "keep_visible_target_y_ratio": 0.45,
        "keep_visible_deadzone_x_px": 130,
        "keep_visible_deadzone_y_px": 90,
        "keep_visible_track_gain_x": 0.08,
        "keep_visible_track_gain_y": 0.08,
        "keep_visible_track_max_dx_px": 55,
        "keep_visible_track_max_dy_px": 40,
        "keep_visible_track_hold_s": 0.08,
        "keep_visible_track_invert_x": False,
        "keep_visible_track_invert_y": False,
    },
    "item_picker": {
        "enabled": True,
        "pick_before_new_target": True,
        "pick_interval_s": 0.25,
        "pick_with_key_z": False,
        "pick_button": "left",
        "pick_hold_s": 0.03,
        "pick_move_settle_s": 0.04,
        "pick_offset_x_px": 0,
        "pick_offset_y_px": 0,
    },
    "auto_keys": {
        "enabled": False,
        "press_count": 2,
        "press_hold_s": 0.05,
        "press_gap_s": 0.04,
        "use_key_down_up": True,
        "schedule": [],
    },
    "prefer_autoit_click": False,
    "prefer_pywinauto_click": False,
    "click_backend": "",
    "arduino_port": "COM6",
    "arduino_baudrate": 115200,
    "arduino_timeout_s": 1.0,
    "arduino_connect_delay_s": 2.0,
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def ensure_config(config_path: Path) -> None:
    if config_path.exists():
        return
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        json.dumps(DEFAULT_CONFIG, indent=2, ensure_ascii=True),
        encoding="utf-8",
    )
    print(f"[INFO] Utworzono domyslny config: {config_path}")
    print("[INFO] Uzupelnij sekcje 'targets' w configu swoimi obrazami.")


def load_config(config_path: Path) -> dict[str, Any]:
    ensure_config(config_path)
    try:
        loaded = json.loads(config_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Bledny JSON w pliku config: {config_path} ({exc})") from exc
    if not isinstance(loaded, dict):
        raise SystemExit("Config musi byc obiektem JSON.")
    return deep_merge(DEFAULT_CONFIG, loaded)
