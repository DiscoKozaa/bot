from __future__ import annotations

import argparse
import math
import sys
import time
from pathlib import Path
from typing import Any

from config_utils import load_config
from input_controller import InputController, create_input_controller
from matching_utils import MatchResult, TargetSpec, find_target_matches, load_target_images, load_targets

try:
    import cv2
    import mss
    import numpy as np
except ModuleNotFoundError as exc:
    missing = exc.name or "unknown"
    raise SystemExit(
        f"Brak biblioteki '{missing}'. Uruchom: pip install -r requirements.txt"
    ) from exc

try:
    from PIL import Image as _PILImage, ImageDraw as _ImageDraw, ImageFont as _ImageFont
    _PIL_AVAILABLE = True
except ImportError:
    _PIL_AVAILABLE = False


def _configure_stdio() -> None:
    # Avoid crash on terminals that cannot encode some Unicode characters.
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(errors="replace", line_buffering=True)
            except TypeError:
                try:
                    stream.reconfigure(errors="replace")
                except Exception:
                    pass
            except Exception:
                pass


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Realtime screen bot (search -> engage -> attack)"
    )
    parser.add_argument("--config", type=str, default="bot_config.json")
    parser.add_argument("--left", type=int)
    parser.add_argument("--top", type=int)
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--preview", dest="preview", action="store_true")
    parser.add_argument("--no-preview", dest="preview", action="store_false")
    parser.set_defaults(preview=None)
    parser.add_argument("--preview-only", action="store_true", default=False,
                        help="Show preview without performing any actions (for testing).")
    return parser.parse_args()


def normalize_region(raw_region: dict[str, Any]) -> dict[str, int]:
    region = {
        "left": int(raw_region.get("left", 0)),
        "top": int(raw_region.get("top", 0)),
        "width": int(raw_region.get("width", 0)),
        "height": int(raw_region.get("height", 0)),
    }
    if region["width"] <= 0 or region["height"] <= 0:
        raise SystemExit("Region width/height musza byc > 0.")
    return region


def normalize_optional_region(raw_region: Any) -> dict[str, int] | None:
    if not isinstance(raw_region, dict):
        return None
    try:
        region = {
            "left": int(raw_region.get("left", 0)),
            "top": int(raw_region.get("top", 0)),
            "width": int(raw_region.get("width", 0)),
            "height": int(raw_region.get("height", 0)),
        }
    except (TypeError, ValueError):
        return None
    if region["width"] <= 0 or region["height"] <= 0:
        return None
    return region


def parse_hsv_triplet(raw_value: Any, default: tuple[int, int, int]) -> tuple[int, int, int]:
    if isinstance(raw_value, (list, tuple)) and len(raw_value) == 3:
        try:
            h = int(raw_value[0])
            s = int(raw_value[1])
            v = int(raw_value[2])
            return (
                max(0, min(179, h)),
                max(0, min(255, s)),
                max(0, min(255, v)),
            )
        except (TypeError, ValueError):
            pass
    return default


def detect_minimap_player_pose(
    frame_bgr: np.ndarray,
    hsv_low: tuple[int, int, int],
    hsv_high: tuple[int, int, int],
    min_area_px: float,
    max_area_px: float,
    heading_tip_ratio: float = 1.35,
) -> tuple[tuple[float, float], tuple[float, float] | None] | None:
    if frame_bgr.size == 0:
        return None
    frame_hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    mask = cv2.inRange(frame_hsv, np.array(hsv_low, dtype=np.uint8), np.array(hsv_high, dtype=np.uint8))
    kernel = np.ones((3, 3), dtype=np.uint8)
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, kernel, iterations=1)
    mask = cv2.morphologyEx(mask, cv2.MORPH_CLOSE, kernel, iterations=1)
    contours, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    best_pose: tuple[tuple[float, float], tuple[float, float] | None] | None = None
    best_area = 0.0
    for contour in contours:
        area = float(cv2.contourArea(contour))
        if area < min_area_px or area > max_area_px:
            continue
        moments = cv2.moments(contour)
        if moments["m00"] == 0:
            continue
        cx = float(moments["m10"] / moments["m00"])
        cy = float(moments["m01"] / moments["m00"])
        heading_vec: tuple[float, float] | None = None
        points = contour.reshape(-1, 2).astype(np.float32)
        if points.shape[0] >= 3:
            center = np.array([cx, cy], dtype=np.float32)
            deltas = points - center
            dists = np.linalg.norm(deltas, axis=1)
            if dists.size > 0:
                max_dist = float(np.max(dists))
                mean_dist = float(np.mean(dists)) if float(np.mean(dists)) > 1e-6 else 1e-6
                ratio = max_dist / mean_dist
                if ratio >= max(1.05, float(heading_tip_ratio)):
                    tip_idx = int(np.argmax(dists))
                    tip = points[tip_idx]
                    hvx = float(tip[0] - cx)
                    hvy = float(tip[1] - cy)
                    hnorm = math.hypot(hvx, hvy)
                    if hnorm > 1e-6:
                        heading_vec = (hvx / hnorm, hvy / hnorm)
        if area > best_area:
            best_area = area
            best_pose = ((cx, cy), heading_vec)
    return best_pose


def detect_minimap_player_marker(
    frame_bgr: np.ndarray,
    hsv_low: tuple[int, int, int],
    hsv_high: tuple[int, int, int],
    min_area_px: float,
    max_area_px: float,
) -> tuple[float, float] | None:
    pose = detect_minimap_player_pose(
        frame_bgr,
        hsv_low=hsv_low,
        hsv_high=hsv_high,
        min_area_px=min_area_px,
        max_area_px=max_area_px,
    )
    if pose is None:
        return None
    return pose[0]


def find_best_template_match(
    frame_gray: np.ndarray,
    template_set: list[tuple[np.ndarray, Path]],
    *,
    match_name: str,
    threshold: float | None,
) -> MatchResult | None:
    best_match: MatchResult | None = None
    for template_image, template_path in template_set:
        result = cv2.matchTemplate(frame_gray, template_image, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if threshold is not None and max_val < threshold:
            continue
        hr, wr = template_image.shape
        candidate = MatchResult(
            name=match_name,
            score=float(max_val),
            top_left=(int(max_loc[0]), int(max_loc[1])),
            width=int(wr),
            height=int(hr),
            template_path=template_path,
        )
        if best_match is None or candidate.score > best_match.score:
            best_match = candidate
    return best_match


def clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


_pil_font_cache: dict[int, Any] = {}

def _pil_font(size: int) -> Any:
    if not _PIL_AVAILABLE:
        return None
    if size in _pil_font_cache:
        return _pil_font_cache[size]
    candidates = ["segoeui.ttf", "arial.ttf", "calibri.ttf", "DejaVuSans.ttf"]
    font = None
    for name in candidates:
        try:
            font = _ImageFont.truetype(name, size)
            break
        except (OSError, IOError):
            continue
    if font is None:
        font = _ImageFont.load_default()
    _pil_font_cache[size] = font
    return font


def _bgr_to_int(bgr: tuple[int, int, int]) -> tuple[int, int, int]:
    """Convert OpenCV BGR tuple to PIL RGB tuple."""
    return (bgr[2], bgr[1], bgr[0])


def draw_preview_frame(
    frame_bgr: "np.ndarray",
    state: str,
    display_matches: list,
    click_markers: list[tuple[int, int, str, float]],
    now_ts: float,
    click_marker_ttl_s: float,
    locked_target_name: str = "",
    player_anchor_detected: bool = False,
    player_anchor_score: float = 0.0,
) -> "np.ndarray":
    """Draw state label and match boxes using PIL (supports Unicode/Polish chars)."""
    def _marker_style(kind: str) -> tuple[tuple[int, int, int], str]:
        if kind == "target_click":
            return (0, 255, 255), "TARGET"
        if kind == "item_click":
            return (0, 200, 120), "ITEM"
        if kind == "respawn_click":
            return (255, 80, 80), "RESPAWN"
        if kind == "anchor_click":
            return (80, 220, 255), "ANCHOR"
        if kind == "patrol_click":
            return (255, 255, 0), "PATROL"
        return (180, 180, 255), kind.upper()

    state_label = f"STATE: {state}"
    if locked_target_name:
        state_label += f" LOCK: {locked_target_name}"
    state_label += (
        f" ANCHOR:{'ON' if player_anchor_detected else 'OFF'}"
        + (f"({player_anchor_score:.2f})" if player_anchor_detected else "")
    )

    if not _PIL_AVAILABLE:
        # Fallback to cv2.putText (ASCII only)
        color = (0, 255, 0) if state == "ENGAGE" else (0, 180, 255)
        cv2.putText(frame_bgr, state_label, (10, 28),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, color, 2, cv2.LINE_AA)
        for idx, match in enumerate(display_matches):
            p1 = match.top_left
            p2 = (p1[0] + match.width, p1[1] + match.height)
            box_color = (0, 255, 0) if idx == 0 else (255, 165, 0)
            cv2.rectangle(frame_bgr, p1, p2, box_color, 2)
            cv2.putText(frame_bgr, f"{match.name} {match.score:.2f}",
                        (p1[0], max(20, p1[1] - 8)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, box_color, 2, cv2.LINE_AA)
        if click_marker_ttl_s > 0:
            for mx, my, marker_kind, marker_ts in click_markers:
                age = now_ts - marker_ts
                if age < 0 or age > click_marker_ttl_s:
                    continue
                life = max(0.0, 1.0 - (age / click_marker_ttl_s))
                marker_color, marker_label = _marker_style(marker_kind)
                radius = 6 + int(8 * life)
                thickness = 1 + int(2 * life)
                cv2.circle(frame_bgr, (int(mx), int(my)), radius, marker_color, thickness, cv2.LINE_AA)
                cv2.putText(
                    frame_bgr,
                    marker_label,
                    (int(mx) + 10, int(my) - 8),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.45,
                    marker_color,
                    1,
                    cv2.LINE_AA,
                )
        return frame_bgr

    # Convert BGR -> RGB -> PIL
    frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
    pil_img = _PILImage.fromarray(frame_rgb)
    draw = _ImageDraw.Draw(pil_img)

    state_color = (0, 255, 0) if state == "ENGAGE" else (0, 180, 255)
    font_large = _pil_font(20)
    font_small = _pil_font(15)
    draw.text((10, 8), state_label, font=font_large, fill=state_color)

    for idx, match in enumerate(display_matches):
        x, y = match.top_left
        x2, y2 = x + match.width, y + match.height
        box_color = (0, 255, 0) if idx == 0 else (255, 165, 0)
        draw.rectangle([x, y, x2, y2], outline=box_color, width=2)
        label = f"{match.name} {match.score:.2f}"
        text_y = max(2, y - 18)
        draw.text((x, text_y), label, font=font_small, fill=box_color)

    if click_marker_ttl_s > 0:
        for mx, my, marker_kind, marker_ts in click_markers:
            age = now_ts - marker_ts
            if age < 0 or age > click_marker_ttl_s:
                continue
            life = max(0.0, 1.0 - (age / click_marker_ttl_s))
            marker_color_bgr, marker_label = _marker_style(marker_kind)
            marker_color = _bgr_to_int(marker_color_bgr)
            radius = 6 + int(8 * life)
            thickness = 1 + int(2 * life)
            draw.ellipse(
                [mx - radius, my - radius, mx + radius, my + radius],
                outline=marker_color,
                width=thickness,
            )
            draw.text((mx + 10, my - 14), marker_label, font=font_small, fill=marker_color)

    # Convert back PIL RGB -> BGR numpy
    result = np.array(pil_img)
    return cv2.cvtColor(result, cv2.COLOR_RGB2BGR)


def parse_patrol_points(raw_points: Any) -> list[tuple[float, float]]:
    if not isinstance(raw_points, list):
        return []
    points: list[tuple[float, float]] = []
    for point in raw_points:
        if not isinstance(point, list) or len(point) != 2:
            continue
        try:
            x = clamp01(float(point[0]))
            y = clamp01(float(point[1]))
        except (TypeError, ValueError):
            continue
        points.append((x, y))
    return points


def match_center_local(match: MatchResult) -> tuple[int, int]:
    return (
        int(match.top_left[0] + match.width * 0.5),
        int(match.top_left[1] + match.height * 0.5),
    )


def pick_locked_match(
    matches: list[MatchResult],
    locked_name: str | None,
    locked_center_local: tuple[int, int] | None,
    reacquire_radius_px: float,
) -> MatchResult | None:
    if not locked_name:
        return None
    same_name = [match for match in matches if match.name == locked_name]
    if not same_name:
        return None
    if locked_center_local is None:
        return same_name[0]

    best_match: MatchResult | None = None
    best_distance: float | None = None
    for candidate in same_name:
        cx, cy = match_center_local(candidate)
        distance = math.hypot(cx - locked_center_local[0], cy - locked_center_local[1])
        if best_distance is None or distance < best_distance:
            best_distance = distance
            best_match = candidate
    if best_match is None:
        return None
    if best_distance is not None and best_distance > max(1.0, reacquire_radius_px):
        return None
    return best_match


def pick_match_closest_to_center(
    matches: list[MatchResult],
    region_width: int,
    region_height: int,
) -> MatchResult | None:
    if not matches:
        return None
    cx = region_width * 0.5
    cy = region_height * 0.5
    return min(
        matches,
        key=lambda match: (
            math.hypot(match_center_local(match)[0] - cx, match_center_local(match)[1] - cy),
            -match.score,
        ),
    )


def pick_match_closest_to_point(
    matches: list[MatchResult],
    point_x: float,
    point_y: float,
    *,
    use_click_anchor: bool = False,
    click_offset_x_px: int = 0,
    click_offset_y_px: int = 0,
) -> MatchResult | None:
    if not matches:
        return None

    def _point_for(match: MatchResult) -> tuple[int, int]:
        if use_click_anchor:
            # Keep target-selection metric aligned with real click point:
            # center X and a bit below the detected label.
            px = int(match.top_left[0] + match.width * 0.5) + int(click_offset_x_px)
            py = int(match.top_left[1] + match.height) + int(click_offset_y_px)
            return px, py
        return match_center_local(match)

    return min(
        matches,
        key=lambda match: math.hypot(
            _point_for(match)[0] - point_x,
            _point_for(match)[1] - point_y,
        ),
    )


def compute_player_focus_local(
    *,
    capture_region: dict[str, int],
    proximity_region: dict[str, int] | None,
) -> tuple[float, float]:
    # Prefer center of user-selected proximity zone (usually around player).
    if proximity_region is not None:
        px = (
            float(proximity_region["left"] - capture_region["left"])
            + (float(proximity_region["width"]) * 0.5)
        )
        py = (
            float(proximity_region["top"] - capture_region["top"])
            + (float(proximity_region["height"]) * 0.5)
        )
        # Accept also partially outside values (for minor region/capture mismatch),
        # but reject extreme values.
        if (
            -capture_region["width"] * 0.5 <= px <= capture_region["width"] * 1.5
            and -capture_region["height"] * 0.5 <= py <= capture_region["height"] * 1.5
        ):
            return px, py
    # Fallback: exact screen center (expected by "closest to center" targeting).
    return float(capture_region["width"]) * 0.5, float(capture_region["height"]) * 0.5


def run_bot(region: dict[str, int], config: dict[str, Any], show_preview: bool, preview_only: bool = False) -> None:
    input_enabled = bool(config.get("input_enabled", True))
    prefer_direct_input = bool(config.get("prefer_direct_input", True))
    prefer_autoit_click = bool(config.get("prefer_autoit_click", False))
    prefer_pywinauto_click = bool(config.get("prefer_pywinauto_click", False))
    click_backend = str(config.get("click_backend", "")).strip().lower()
    vmulti_dll_path = str(config.get("vmulti_dll_path", ".temp\\vmulti-mice\\DLL\\mice.dll")).strip()
    arduino_port = str(config.get("arduino_port", "COM6")).strip()
    try:
        arduino_baudrate = int(config.get("arduino_baudrate", 115200))
    except (TypeError, ValueError):
        arduino_baudrate = 115200
    try:
        arduino_timeout_s = float(config.get("arduino_timeout_s", 1.0))
    except (TypeError, ValueError):
        arduino_timeout_s = 1.0
    try:
        arduino_connect_delay_s = float(config.get("arduino_connect_delay_s", 2.0))
    except (TypeError, ValueError):
        arduino_connect_delay_s = 2.0
    failsafe = bool(config.get("failsafe", True))
    controller: InputController | None = None
    if input_enabled:
        try:
            controller = create_input_controller(
                prefer_direct=prefer_direct_input,
                failsafe=failsafe,
                prefer_autoit_click=prefer_autoit_click,
                prefer_pywinauto_click=prefer_pywinauto_click,
                click_backend=click_backend,
                vmulti_dll_path=vmulti_dll_path,
                arduino_port=arduino_port,
                arduino_baudrate=arduino_baudrate,
                arduino_timeout_s=arduino_timeout_s,
                arduino_connect_delay_s=arduino_connect_delay_s,
            )
            backend_line = f"[INFO] input_backend={controller.backend_name}"
            if controller.click_backend_name != controller.backend_name:
                backend_line += f" click_backend={controller.click_backend_name}"
            if controller.click_backend_name == "arduino":
                backend_line += f" arduino_port={arduino_port} baud={arduino_baudrate}"
            if click_backend and controller.click_backend_name != click_backend:
                backend_line += f" requested_click_backend={click_backend}"
            print(backend_line)
            if controller.click_backend_name == "arduino":
                kbd_supported = False
                click_mod = getattr(controller, "click_module", None)
                if click_mod is not None and hasattr(click_mod, "is_keyboard_supported"):
                    try:
                        kbd_supported = bool(click_mod.is_keyboard_supported())
                    except Exception:
                        kbd_supported = False
                print(f"[INFO] arduino_keyboard={'on' if kbd_supported else 'off'}")
        except RuntimeError as exc:
            print(f"[WARN] Input disabled: {exc}")
            input_enabled = False
    if not input_enabled:
        print("[INFO] input_backend=disabled (detection-only mode)")

    config_path = Path(config.get("_config_path", "bot_config.json"))
    config_dir = config_path.parent
    detection = config.get("detection", {})
    combat = config.get("combat", {})
    navigation = config.get("navigation", {})
    minimap = config.get("minimap", {})
    anti_stuck = config.get("anti_stuck", {})
    proximity_combat = config.get("proximity_combat", {})
    auto_respawn = config.get("auto_respawn", {})
    player_anchor = config.get("player_anchor", {})
    item_picker = config.get("item_picker", {})
    auto_keys = config.get("auto_keys", {})
    if not isinstance(player_anchor, dict):
        player_anchor = {}
    if not isinstance(auto_keys, dict):
        auto_keys = {}

    all_targets = load_targets(config, config_dir)
    combat_targets = [target for target in all_targets if target.category != "item"]
    item_targets = [target for target in all_targets if target.category == "item"]
    raw_active = detection.get("active_targets")
    active_filters: set[str] = set()
    if isinstance(raw_active, list):
        active_filters = {
            str(entry).strip()
            for entry in raw_active
            if isinstance(entry, str) and entry.strip()
        }
    if active_filters:
        combat_targets = [target for target in combat_targets if target.name in active_filters]
    if not combat_targets:
        raise SystemExit("Brak targetow pasujacych do aktywnych nazw. Sprawdz config.")
    templates = load_target_images(combat_targets)
    if not templates:
        raise SystemExit("Brak zaladowanych templatek targetow. Sprawdz sciezki plikow.")

    raw_active_items = detection.get("active_items")
    active_item_filters: set[str] = set()
    if isinstance(raw_active_items, list):
        active_item_filters = {
            str(entry).strip()
            for entry in raw_active_items
            if isinstance(entry, str) and entry.strip()
        }
    if active_item_filters:
        item_targets = [target for target in item_targets if target.name in active_item_filters]

    item_pick_enabled = bool(item_picker.get("enabled", True))
    item_pick_before_new_target = bool(item_picker.get("pick_before_new_target", True))
    item_pick_interval_s = max(0.0, float(item_picker.get("pick_interval_s", 0.25)))
    item_pick_with_key_z = bool(item_picker.get("pick_with_key_z", False))
    item_pick_key_z_interval_s = max(0.05, float(item_picker.get("pick_key_z_interval_s", 0.5)))
    item_pick_button_raw = str(item_picker.get("pick_button", "left")).strip().lower()
    item_pick_button = (
        item_pick_button_raw
        if item_pick_button_raw in {"left", "right", "middle"}
        else "left"
    )
    item_pick_hold_s = max(0.0, float(item_picker.get("pick_hold_s", 0.03)))
    item_pick_move_settle_s = max(0.0, float(item_picker.get("pick_move_settle_s", 0.03)))
    try:
        item_pick_offset_x_px = int(item_picker.get("pick_offset_x_px", 0))
    except (TypeError, ValueError):
        item_pick_offset_x_px = 0
    try:
        item_pick_offset_y_px = int(item_picker.get("pick_offset_y_px", 0))
    except (TypeError, ValueError):
        item_pick_offset_y_px = 0
    item_pick_detect_delay_s = max(0.0, float(item_picker.get("pick_detect_delay_s", 0.3)))
    item_templates: dict[str, list[tuple[np.ndarray, Path]]] = {}
    if item_pick_enabled and item_targets:
        item_templates = load_target_images(item_targets)
    auto_respawn_enabled = bool(auto_respawn.get("enabled", False))
    auto_respawn_threshold = clamp01(float(auto_respawn.get("threshold", 0.82)))
    auto_respawn_click_delay_s = max(0.0, float(auto_respawn.get("click_delay_s", 0.4)))
    auto_respawn_post_pause_s = max(0.0, float(auto_respawn.get("post_respawn_pause_s", 1.6)))
    auto_respawn_click_button_raw = str(auto_respawn.get("click_button", "left")).strip().lower()
    auto_respawn_click_button = (
        auto_respawn_click_button_raw
        if auto_respawn_click_button_raw in {"left", "right", "middle"}
        else "left"
    )
    auto_respawn_click_hold_s = max(0.0, float(auto_respawn.get("click_hold_s", 0.04)))
    try:
        auto_respawn_click_offset_x_px = int(auto_respawn.get("click_offset_x_px", 0))
    except (TypeError, ValueError):
        auto_respawn_click_offset_x_px = 0
    try:
        auto_respawn_click_offset_y_px = int(auto_respawn.get("click_offset_y_px", 0))
    except (TypeError, ValueError):
        auto_respawn_click_offset_y_px = 0
    auto_respawn_paths: list[Path] = []
    auto_respawn_files = auto_respawn.get("files")
    auto_respawn_file = str(auto_respawn.get("file", "")).strip()
    if isinstance(auto_respawn_files, list):
        for entry in auto_respawn_files:
            path_text = str(entry).strip()
            if not path_text:
                continue
            file_path = Path(path_text)
            if not file_path.is_absolute():
                file_path = (config_dir / file_path).resolve()
            auto_respawn_paths.append(file_path)
    elif auto_respawn_file:
        file_path = Path(auto_respawn_file)
        if not file_path.is_absolute():
            file_path = (config_dir / file_path).resolve()
        auto_respawn_paths.append(file_path)
    auto_respawn_templates: list[tuple[np.ndarray, Path]] = []
    if auto_respawn_enabled and auto_respawn_paths:
        for template_path in auto_respawn_paths:
            buf = np.fromfile(str(template_path), dtype=np.uint8)
            image = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
            if image is None:
                print(f"[WARN] Brak template auto_respawn: {template_path}")
                continue
            auto_respawn_templates.append((image, template_path))
    if auto_respawn_enabled and not auto_respawn_templates:
        print("[WARN] auto_respawn wlaczony, ale brak poprawnych templatek -> feature off")
        auto_respawn_enabled = False

    show_only_best = bool(detection.get("show_only_best", False))
    attack_key = str(combat.get("attack_key", "space")).strip()
    attack_interval_s = max(0.0, float(combat.get("attack_interval_s", 0.25)))
    click_target_interval_s = max(0.0, float(combat.get("click_target_interval_s", 0.2)))
    click_button_raw = str(combat.get("click_button", "left")).strip().lower()
    click_button = click_button_raw if click_button_raw in {"left", "right", "middle"} else ""
    click_hold_s = max(0.0, float(combat.get("click_hold_s", 0.03)))
    click_move_settle_s = max(0.0, float(combat.get("click_move_settle_s", 0.03)))
    click_reaim_before_press = bool(combat.get("click_reaim_before_press", True))
    minimap_heading_tip_ratio = 1.35

    player_anchor_enabled = bool(player_anchor.get("enabled", False))
    player_anchor_threshold = clamp01(float(player_anchor.get("threshold", 0.80)))
    player_anchor_scan_delay_s = max(
        0.0,
        float(player_anchor.get("scan_delay_s", player_anchor.get("click_interval_s", 6.0))),
    )
    player_anchor_scan_max_duration_s = max(
        1.0,
        float(player_anchor.get("scan_max_duration_s", 20.0)),
    )
    player_anchor_after_target_lost_s = max(
        0.0,
        float(player_anchor.get("after_target_lost_s", 1.4)),
    )
    player_anchor_scan_threshold_relax = max(
        0.0,
        min(0.40, float(player_anchor.get("scan_threshold_relax", 0.10))),
    )
    player_anchor_scan_rotate_interval_s = max(
        0.03,
        float(player_anchor.get("scan_rotate_interval_s", 0.16)),
    )
    player_anchor_scan_rotate_dx_px = max(
        0,
        int(player_anchor.get("scan_rotate_dx_px", 85)),
    )
    try:
        player_anchor_scan_rotate_dy_px = int(
            player_anchor.get("scan_rotate_dy_px", -18)
        )
    except (TypeError, ValueError):
        player_anchor_scan_rotate_dy_px = -18
    player_anchor_scan_rotate_hold_s = max(
        0.0,
        float(player_anchor.get("scan_rotate_hold_s", 0.03)),
    )
    player_anchor_resume_pause_s = max(
        0.0,
        float(player_anchor.get("resume_farm_pause_s", 1.2)),
    )
    player_anchor_return_on_no_target = bool(player_anchor.get("return_on_no_target", True))
    player_anchor_return_no_target_s = max(
        0.0,
        float(player_anchor.get("return_no_target_s", 2.5)),
    )
    player_anchor_return_click_cooldown_s = max(
        0.2,
        float(
            player_anchor.get(
                "return_click_cooldown_s",
                max(1.0, player_anchor_resume_pause_s),
            )
        ),
    )
    player_anchor_return_pause_s = max(
        0.0,
        float(player_anchor.get("return_pause_s", player_anchor_resume_pause_s)),
    )
    player_anchor_hunt_enabled = bool(player_anchor.get("hunt_when_no_target", True))
    player_anchor_hunt_interval_s = max(
        0.03,
        float(player_anchor.get("hunt_interval_s", 0.20)),
    )
    try:
        player_anchor_hunt_dx_px = int(
            player_anchor.get("hunt_dx_px", max(24, player_anchor_scan_rotate_dx_px))
        )
    except (TypeError, ValueError):
        player_anchor_hunt_dx_px = max(24, player_anchor_scan_rotate_dx_px)
    player_anchor_hunt_dx_px = max(1, abs(player_anchor_hunt_dx_px))
    try:
        player_anchor_hunt_dy_px = int(
            player_anchor.get("hunt_dy_px", max(16, abs(player_anchor_scan_rotate_dy_px)))
        )
    except (TypeError, ValueError):
        player_anchor_hunt_dy_px = max(16, abs(player_anchor_scan_rotate_dy_px))
    player_anchor_hunt_dy_px = max(1, abs(player_anchor_hunt_dy_px))
    player_anchor_hunt_hold_s = max(
        0.0,
        float(player_anchor.get("hunt_hold_s", player_anchor_scan_rotate_hold_s)),
    )
    try:
        player_anchor_hunt_side_steps = int(player_anchor.get("hunt_side_steps", 6))
    except (TypeError, ValueError):
        player_anchor_hunt_side_steps = 6
    player_anchor_hunt_side_steps = max(1, player_anchor_hunt_side_steps)
    try:
        player_anchor_hunt_vertical_steps = int(player_anchor.get("hunt_vertical_steps", 2))
    except (TypeError, ValueError):
        player_anchor_hunt_vertical_steps = 2
    player_anchor_hunt_vertical_steps = max(1, player_anchor_hunt_vertical_steps)
    try:
        player_anchor_hunt_full_rotation_px = float(
            player_anchor.get(
                "hunt_full_rotation_px",
                max(
                    900.0,
                    float(
                        player_anchor_hunt_dx_px
                        * max(10, player_anchor_hunt_side_steps * 2)
                    ),
                ),
            )
        )
    except (TypeError, ValueError):
        player_anchor_hunt_full_rotation_px = max(
            900.0,
            float(player_anchor_hunt_dx_px * max(10, player_anchor_hunt_side_steps * 2)),
        )
    player_anchor_hunt_full_rotation_px = max(
        float(player_anchor_hunt_dx_px),
        player_anchor_hunt_full_rotation_px,
    )
    try:
        player_anchor_hunt_pitch_up_dy_px = int(
            player_anchor.get("hunt_pitch_up_dy_px", -max(1, player_anchor_hunt_dy_px))
        )
    except (TypeError, ValueError):
        player_anchor_hunt_pitch_up_dy_px = -max(1, player_anchor_hunt_dy_px)
    if player_anchor_hunt_pitch_up_dy_px == 0:
        player_anchor_hunt_pitch_up_dy_px = -max(1, player_anchor_hunt_dy_px)
    player_anchor_multiscale = bool(player_anchor.get("multiscale_enabled", True))
    player_anchor_click_button_raw = str(player_anchor.get("click_button", "left")).strip().lower()
    player_anchor_click_button = (
        player_anchor_click_button_raw
        if player_anchor_click_button_raw in {"left", "right", "middle"}
        else "left"
    )
    player_anchor_click_hold_s = max(0.0, float(player_anchor.get("click_hold_s", 0.04)))
    player_anchor_move_settle_s = max(
        0.0,
        float(player_anchor.get("move_settle_s", click_move_settle_s)),
    )
    try:
        player_anchor_click_offset_x_px = int(player_anchor.get("click_offset_x_px", 0))
    except (TypeError, ValueError):
        player_anchor_click_offset_x_px = 0
    try:
        player_anchor_click_offset_y_px = int(player_anchor.get("click_offset_y_px", 0))
    except (TypeError, ValueError):
        player_anchor_click_offset_y_px = 0
    try:
        player_anchor_click_below_px = int(player_anchor.get("click_below_px", 60))
    except (TypeError, ValueError):
        player_anchor_click_below_px = 60
    player_anchor_keep_visible_enabled = bool(
        player_anchor.get("keep_visible_enabled", False)
    )
    player_anchor_keep_visible_missing_after_s = max(
        0.0,
        float(player_anchor.get("keep_visible_missing_after_s", 0.25)),
    )
    player_anchor_keep_visible_rotate_interval_s = max(
        0.03,
        float(player_anchor.get("keep_visible_rotate_interval_s", 0.18)),
    )
    try:
        player_anchor_keep_visible_rotate_dx_px = int(
            player_anchor.get(
                "keep_visible_rotate_dx_px",
                max(20, int(player_anchor_scan_rotate_dx_px * 0.5)),
            )
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_rotate_dx_px = max(
            20,
            int(player_anchor_scan_rotate_dx_px * 0.5),
        )
    player_anchor_keep_visible_rotate_dx_px = max(
        1,
        abs(player_anchor_keep_visible_rotate_dx_px),
    )
    try:
        player_anchor_keep_visible_rotate_dy_px = int(
            player_anchor.get(
                "keep_visible_rotate_dy_px",
                max(8, int(abs(player_anchor_scan_rotate_dy_px) * 0.5)),
            )
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_rotate_dy_px = max(
            8,
            int(abs(player_anchor_scan_rotate_dy_px) * 0.5),
        )
    player_anchor_keep_visible_rotate_dy_px = max(
        0,
        abs(player_anchor_keep_visible_rotate_dy_px),
    )
    player_anchor_keep_visible_rotate_hold_s = max(
        0.0,
        float(
            player_anchor.get(
                "keep_visible_rotate_hold_s",
                max(0.02, player_anchor_scan_rotate_hold_s),
            )
        ),
    )
    try:
        player_anchor_keep_visible_vertical_flip_every = int(
            player_anchor.get("keep_visible_vertical_flip_every", 2)
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_vertical_flip_every = 2
    player_anchor_keep_visible_vertical_flip_every = max(
        1,
        player_anchor_keep_visible_vertical_flip_every,
    )
    player_anchor_keep_visible_track_enabled = bool(
        player_anchor.get("keep_visible_track_enabled", True)
    )
    player_anchor_keep_visible_track_interval_s = max(
        0.03,
        float(player_anchor.get("keep_visible_track_interval_s", 0.12)),
    )
    player_anchor_keep_visible_target_x_ratio = clamp01(
        float(player_anchor.get("keep_visible_target_x_ratio", 0.50))
    )
    player_anchor_keep_visible_target_y_ratio = clamp01(
        float(player_anchor.get("keep_visible_target_y_ratio", 0.45))
    )
    try:
        player_anchor_keep_visible_deadzone_x_px = int(
            player_anchor.get("keep_visible_deadzone_x_px", 130)
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_deadzone_x_px = 130
    player_anchor_keep_visible_deadzone_x_px = max(
        0,
        abs(player_anchor_keep_visible_deadzone_x_px),
    )
    try:
        player_anchor_keep_visible_deadzone_y_px = int(
            player_anchor.get("keep_visible_deadzone_y_px", 90)
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_deadzone_y_px = 90
    player_anchor_keep_visible_deadzone_y_px = max(
        0,
        abs(player_anchor_keep_visible_deadzone_y_px),
    )
    player_anchor_keep_visible_track_gain_x = max(
        0.01,
        float(player_anchor.get("keep_visible_track_gain_x", 0.08)),
    )
    player_anchor_keep_visible_track_gain_y = max(
        0.01,
        float(player_anchor.get("keep_visible_track_gain_y", 0.08)),
    )
    try:
        player_anchor_keep_visible_track_max_dx_px = int(
            player_anchor.get("keep_visible_track_max_dx_px", 55)
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_track_max_dx_px = 55
    player_anchor_keep_visible_track_max_dx_px = max(
        1,
        abs(player_anchor_keep_visible_track_max_dx_px),
    )
    try:
        player_anchor_keep_visible_track_max_dy_px = int(
            player_anchor.get("keep_visible_track_max_dy_px", 40)
        )
    except (TypeError, ValueError):
        player_anchor_keep_visible_track_max_dy_px = 40
    player_anchor_keep_visible_track_max_dy_px = max(
        1,
        abs(player_anchor_keep_visible_track_max_dy_px),
    )
    player_anchor_keep_visible_track_hold_s = max(
        0.0,
        float(
            player_anchor.get(
                "keep_visible_track_hold_s",
                player_anchor_keep_visible_rotate_hold_s,
            )
        ),
    )
    player_anchor_keep_visible_track_invert_x = bool(
        player_anchor.get("keep_visible_track_invert_x", False)
    )
    player_anchor_keep_visible_track_invert_y = bool(
        player_anchor.get("keep_visible_track_invert_y", False)
    )
    player_anchor_paths: list[Path] = []
    player_anchor_files = player_anchor.get("files")
    player_anchor_file = str(player_anchor.get("file", "")).strip()
    if isinstance(player_anchor_files, list):
        for entry in player_anchor_files:
            path_text = str(entry).strip()
            if not path_text:
                continue
            file_path = Path(path_text)
            if not file_path.is_absolute():
                file_path = (config_dir / file_path).resolve()
            player_anchor_paths.append(file_path)
    elif player_anchor_file:
        file_path = Path(player_anchor_file)
        if not file_path.is_absolute():
            file_path = (config_dir / file_path).resolve()
        player_anchor_paths.append(file_path)
    player_anchor_templates: list[tuple[np.ndarray, Path]] = []
    if player_anchor_enabled and player_anchor_paths:
        for template_path in player_anchor_paths:
            buf = np.fromfile(str(template_path), dtype=np.uint8)
            image = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
            if image is None:
                print(f"[WARN] Brak template player_anchor: {template_path}")
                continue
            template_variants: list[np.ndarray] = [image]
            if player_anchor_multiscale:
                base_h, base_w = image.shape
                seen_sizes = {(base_w, base_h)}
                for scale in (0.94, 0.97, 1.03, 1.06):
                    scaled_w = max(8, int(round(base_w * scale)))
                    scaled_h = max(8, int(round(base_h * scale)))
                    size_key = (scaled_w, scaled_h)
                    if size_key in seen_sizes:
                        continue
                    seen_sizes.add(size_key)
                    interp = cv2.INTER_LINEAR if scale > 1.0 else cv2.INTER_AREA
                    scaled = cv2.resize(image, (scaled_w, scaled_h), interpolation=interp)
                    template_variants.append(scaled)
            for variant in template_variants:
                player_anchor_templates.append((variant, template_path))
    if player_anchor_enabled and not player_anchor_templates:
        print("[WARN] player_anchor wlaczony, ale brak poprawnych templatek -> feature off")
        player_anchor_enabled = False
    try:
        click_target_offset_x_px = int(combat.get("click_target_offset_x_px", 0))
    except (TypeError, ValueError):
        click_target_offset_x_px = 0
    try:
        click_target_offset_y_px = int(combat.get("click_target_offset_y_px", 16))
    except (TypeError, ValueError):
        click_target_offset_y_px = 16
    center_tolerance_px = float(combat.get("center_tolerance_px", 110))
    click_only_when_off_center = bool(combat.get("click_only_when_off_center", False))
    click_on_lock_acquire = bool(combat.get("click_on_lock_acquire", True))
    target_switch_min_hold_s = max(
        0.0,
        float(combat.get("target_switch_min_hold_s", 1.0)),
    )
    click_min_stable_frames = max(0, int(combat.get("click_min_stable_frames", 2)))
    click_stability_radius_px = max(
        1.0,
        float(combat.get("click_stability_radius_px", 80.0)),
    )
    click_prediction_enabled = bool(combat.get("click_prediction_enabled", True))
    click_prediction_lead_s = max(0.0, float(combat.get("click_prediction_lead_s", 0.06)))
    click_prediction_max_px = max(0.0, float(combat.get("click_prediction_max_px", 18.0)))
    click_prediction_center_limit_px = max(
        1.0,
        float(combat.get("click_prediction_center_limit_px", 170.0)),
    )
    skill_keys = [str(key) for key in combat.get("skill_keys", []) if str(key).strip()]
    skill_interval_s = max(0.0, float(combat.get("skill_interval_s", 3.0)))
    skill_press_count = max(1, int(combat.get("skill_press_count", 2)))
    skill_press_hold_s = max(0.0, float(combat.get("skill_press_hold_s", 0.05)))
    skill_press_gap_s = max(0.0, float(combat.get("skill_press_gap_s", 0.04)))
    skill_use_key_down_up = bool(combat.get("skill_use_key_down_up", True))
    auto_keys_enabled = bool(auto_keys.get("enabled", False))
    auto_key_press_count = max(1, int(auto_keys.get("press_count", 2)))
    auto_key_press_hold_s = max(0.0, float(auto_keys.get("press_hold_s", 0.05)))
    auto_key_press_gap_s = max(0.0, float(auto_keys.get("press_gap_s", 0.04)))
    auto_key_use_key_down_up = bool(auto_keys.get("use_key_down_up", True))
    auto_keys_allowed = {"1", "2", "3", "4", "f1", "f2", "f3", "f4"}
    auto_key_schedule: list[tuple[str, float]] = []
    raw_auto_schedule = auto_keys.get("schedule")
    if isinstance(raw_auto_schedule, list):
        for entry in raw_auto_schedule:
            if not isinstance(entry, dict):
                continue
            key_name = str(entry.get("key", "")).strip().lower()
            if key_name not in auto_keys_allowed:
                continue
            try:
                interval_s = float(entry.get("interval_s", 0.0))
            except (TypeError, ValueError):
                continue
            if interval_s <= 0:
                continue
            auto_key_schedule.append((key_name, interval_s))
    if auto_keys_enabled and not auto_key_schedule:
        print("[WARN] auto_keys wlaczone, ale harmonogram pusty lub nieprawidlowy -> feature off")
        auto_keys_enabled = False

    hold_target_timeout_s = float(detection.get("hold_target_timeout_s", 1.4))
    lock_target_enabled = bool(detection.get("lock_target_enabled", True))
    strict_lock_target = bool(detection.get("strict_lock_target", True))
    prefer_center_target = bool(detection.get("prefer_center_target", True))
    near_player_priority_enabled = bool(
        detection.get("prioritize_near_player_targets", True)
    )
    near_player_priority_grace_s = max(
        0.0,
        float(detection.get("near_player_grace_s", 1.0)),
    )
    lock_lost_timeout_s = max(
        0.0,
        float(detection.get("lock_lost_timeout_s", hold_target_timeout_s)),
    )
    lock_switch_grace_s = max(
        0.0,
        min(
            lock_lost_timeout_s,
            float(detection.get("lock_switch_grace_s", 0.20)),
        ),
    )
    lock_reacquire_radius_px = max(
        1.0,
        float(detection.get("lock_reacquire_radius_px", 170.0)),
    )
    lock_far_switch_delta_px = max(
        1.0,
        float(detection.get("lock_far_switch_delta_px", 120.0)),
    )
    click_marker_ttl_s = max(0.0, float(detection.get("click_marker_ttl_s", 1.1)))
    click_marker_max = max(1, int(detection.get("click_marker_max", 30)))
    fps_log_interval_s = max(0.1, float(detection.get("fps_log_interval_s", 1.0)))
    target_fps = max(0.0, float(detection.get("target_fps", 0.0)))
    target_frame_s = (1.0 / target_fps) if target_fps > 0 else 0.0
    loop_sleep_s = max(0.0, float(detection.get("loop_sleep_s", 0.005)))
    ignore_top_px = max(0, int(detection.get("ignore_top_px", 0)))

    search_forward_key = str(navigation.get("search_forward_key", "w")).strip().lower()
    if not search_forward_key:
        search_forward_key = str(navigation.get("forward_key", "w")).strip().lower() or "w"
    search_forward_continuous = bool(navigation.get("search_forward_continuous", True))
    search_forward_interval_s = max(0.0, float(navigation.get("search_forward_interval_s", 0.55)))
    search_forward_hold_s = max(0.0, float(navigation.get("search_forward_hold_s", 0.22)))
    search_scan_after_s = max(0.0, float(navigation.get("search_scan_after_s", 3.5)))
    search_scan_full_turn_before_move = bool(navigation.get("search_scan_full_turn_before_move", True))
    search_scan_full_rotation_px = max(1.0, float(navigation.get("search_scan_full_rotation_px", 900.0)))
    search_scan_speed_multiplier = max(1.0, float(navigation.get("search_scan_speed_multiplier", 1.8)))
    search_zoom_out_enabled = bool(navigation.get("search_zoom_out_enabled", True))
    search_zoom_step = int(navigation.get("search_zoom_step", -10))
    search_zoom_interval_s = max(0.0, float(navigation.get("search_zoom_interval_s", 0.35)))
    search_zoom_start_after_s = max(
        0.0,
        float(navigation.get("search_zoom_start_after_s", 1.2)),
    )
    try:
        search_zoom_max_steps_per_search = int(
            navigation.get("search_zoom_max_steps_per_search", 3)
        )
    except (TypeError, ValueError):
        search_zoom_max_steps_per_search = 3
    search_zoom_max_steps_per_search = max(0, search_zoom_max_steps_per_search)
    search_rotate_enabled = bool(navigation.get("search_rotate_enabled", True))
    search_rotate_button_raw = str(navigation.get("search_rotate_button", "right")).strip().lower()
    search_rotate_button = (
        search_rotate_button_raw
        if search_rotate_button_raw in {"left", "right", "middle"}
        else "right"
    )
    search_rotate_dx_px = int(navigation.get("search_rotate_dx_px", 36))
    search_rotate_dy_px = int(navigation.get("search_rotate_dy_px", 0))
    search_rotate_interval_s = max(0.0, float(navigation.get("search_rotate_interval_s", 0.6)))
    search_rotate_hold_s = max(0.0, float(navigation.get("search_rotate_hold_s", 0.08)))
    try:
        search_rotate_smooth_steps = int(navigation.get("search_rotate_smooth_steps", 4))
    except (TypeError, ValueError):
        search_rotate_smooth_steps = 4
    search_rotate_smooth_steps = max(1, search_rotate_smooth_steps)
    search_rotate_smooth_step_delay_s = max(
        0.0,
        float(navigation.get("search_rotate_smooth_step_delay_s", 0.008)),
    )
    try:
        search_rotate_max_step_px = int(navigation.get("search_rotate_max_step_px", 22))
    except (TypeError, ValueError):
        search_rotate_max_step_px = 22
    search_rotate_max_step_px = max(1, search_rotate_max_step_px)
    try:
        search_rotate_max_action_px = int(navigation.get("search_rotate_max_action_px", 90))
    except (TypeError, ValueError):
        search_rotate_max_action_px = 90
    search_rotate_max_action_px = max(1, search_rotate_max_action_px)
    search_rotate_vertical_enabled = bool(
        navigation.get("search_rotate_vertical_enabled", True)
    )
    try:
        search_rotate_vertical_dy_px = int(
            navigation.get("search_rotate_vertical_dy_px", -18)
        )
    except (TypeError, ValueError):
        search_rotate_vertical_dy_px = -18
    search_rotate_vertical_up_only = bool(
        navigation.get("search_rotate_vertical_up_only", True)
    )
    try:
        search_rotate_vertical_flip_every = int(
            navigation.get("search_rotate_vertical_flip_every", 2)
        )
    except (TypeError, ValueError):
        search_rotate_vertical_flip_every = 2
    search_rotate_vertical_flip_every = max(1, search_rotate_vertical_flip_every)
    search_rotate_vertical_after_s = max(
        0.0,
        float(navigation.get("search_rotate_vertical_after_s", 1.2)),
    )
    search_rotate_alternate = bool(navigation.get("search_rotate_alternate", False))
    search_scan_full_turn_effective = bool(
        search_scan_full_turn_before_move
        and search_rotate_enabled
        and (abs(search_rotate_dx_px) + abs(search_rotate_dy_px) > 0)
    )
    fast_scan_after_s = max(0.0, float(navigation.get("fast_scan_after_s", 6.0)))
    fast_scan_interval_s = max(0.05, float(navigation.get("fast_scan_interval_s", 0.20)))
    fast_scan_dx_multiplier = max(1.0, float(navigation.get("fast_scan_dx_multiplier", 2.5)))
    fast_scan_zoom_interval_s = max(0.05, float(navigation.get("fast_scan_zoom_interval_s", 0.10)))
    minimap_enabled = bool(minimap.get("enabled", False))
    minimap_region = normalize_optional_region(minimap.get("region"))
    minimap_player_hsv_low = parse_hsv_triplet(minimap.get("player_hsv_low"), (75, 80, 110))
    minimap_player_hsv_high = parse_hsv_triplet(minimap.get("player_hsv_high"), (115, 255, 255))
    minimap_player_min_area_px = max(1.0, float(minimap.get("player_min_area_px", 6.0)))
    minimap_player_max_area_px = max(minimap_player_min_area_px, float(minimap.get("player_max_area_px", 420.0)))
    minimap_lost_timeout_s = max(0.2, float(minimap.get("lost_timeout_s", 1.8)))
    minimap_stuck_check_interval_s = max(0.2, float(minimap.get("stuck_check_interval_s", 0.8)))
    minimap_stuck_distance_px = max(0.5, float(minimap.get("stuck_distance_px", 2.5)))
    minimap_stuck_timeout_s = max(0.6, float(minimap.get("stuck_timeout_s", 3.2)))
    minimap_disable_stuck_during_engage = bool(minimap.get("disable_stuck_during_engage", True))
    minimap_turnaround_cooldown_s = max(0.1, float(minimap.get("turnaround_cooldown_s", 2.0)))
    minimap_turnaround_no_target_grace_s = max(
        0.0,
        float(minimap.get("turnaround_no_target_grace_s", 1.2)),
    )
    minimap_recover_freeze_s = max(0.0, float(minimap.get("recover_freeze_s", 1.8)))
    minimap_turnaround_rotate_dx_px = int(minimap.get("turnaround_rotate_dx_px", 130))
    minimap_turnaround_rotate_dy_px = int(minimap.get("turnaround_rotate_dy_px", 0))
    minimap_turnaround_rotate_hold_s = max(0.0, float(minimap.get("turnaround_rotate_hold_s", 0.10)))
    minimap_turnaround_forward_s = max(0.0, float(minimap.get("turnaround_forward_s", 1.1)))
    minimap_turnaround_button_raw = str(minimap.get("turnaround_button", "right")).strip().lower()
    minimap_turnaround_button = (
        minimap_turnaround_button_raw
        if minimap_turnaround_button_raw in {"left", "right", "middle"}
        else "right"
    )
    minimap_enforce_farm_area = False
    minimap_restrict_to_proximity_region = bool(minimap.get("restrict_to_proximity_region", True))
    minimap_fallback_target_max_distance_px = max(
        30.0,
        float(minimap.get("fallback_target_max_distance_px", 260.0)),
    )
    anti_stuck_enabled = bool(anti_stuck.get("enabled", False))
    anti_stuck_mode = str(anti_stuck.get("mode", "frame_motion")).strip().lower() or "frame_motion"
    anti_stuck_check_interval_s = max(0.05, float(anti_stuck.get("check_interval_s", 0.35)))
    anti_stuck_diff_threshold = max(0.1, float(anti_stuck.get("diff_threshold", 2.2)))
    anti_stuck_timeout_s = max(0.3, float(anti_stuck.get("stuck_timeout_s", 2.4)))
    anti_stuck_arm_after_move_s = max(0.0, float(anti_stuck.get("arm_after_move_s", 0.9)))
    if anti_stuck_mode != "frame_motion":
        print(f"[WARN] anti_stuck mode '{anti_stuck_mode}' unsupported -> anti_stuck off")
        anti_stuck_enabled = False
    proximity_combat_enabled = bool(proximity_combat.get("enabled", False))
    proximity_combat_region = normalize_optional_region(proximity_combat.get("region"))
    proximity_trigger_min_matches = max(1, int(proximity_combat.get("trigger_min_matches", 1)))
    proximity_hold_key = str(proximity_combat.get("hold_key", "space")).strip().lower()
    proximity_only_with_movement = bool(proximity_combat.get("only_with_movement", True))
    proximity_release_delay_s = max(0.0, float(proximity_combat.get("release_delay_s", 0.35)))
    proximity_orbit_enabled = bool(proximity_combat.get("orbit_enabled", True))
    raw_proximity_orbit_keys = proximity_combat.get("orbit_keys", ["w", "a", "s", "d"])
    proximity_orbit_keys: list[str] = []
    if isinstance(raw_proximity_orbit_keys, list):
        for key_raw in raw_proximity_orbit_keys:
            key = str(key_raw).strip().lower()
            if key:
                proximity_orbit_keys.append(key)
    if not proximity_orbit_keys:
        proximity_orbit_keys = ["w", "a", "s", "d"]
    proximity_orbit_interval_s = max(0.05, float(proximity_combat.get("orbit_interval_s", 0.22)))
    proximity_orbit_hold_s = max(0.0, float(proximity_combat.get("orbit_hold_s", 0.08)))
    if not proximity_hold_key:
        proximity_combat_enabled = False
    if proximity_combat_enabled and proximity_combat_region is None:
        print("[WARN] proximity combat wlaczony, ale region jest nieprawidlowy -> feature off")
        proximity_combat_enabled = False
    if minimap_enabled and minimap_region is None:
        print("[WARN] minimap tracker wlaczony, ale region minimapy jest nieprawidlowy -> tracker off")
        minimap_enabled = False
    if near_player_priority_enabled and proximity_combat_region is None:
        print("[WARN] near_player_priority wlaczony, ale region proximity jest nieprawidlowy -> feature off")
        near_player_priority_enabled = False
    health_potion = config.get("health_potion", {})
    health_potion_enabled = bool(health_potion.get("enabled", False))
    health_potion_region = normalize_optional_region(health_potion.get("region"))
    health_potion_key = str(health_potion.get("potion_key", "1")).strip() or "1"
    health_potion_threshold_pct = max(1.0, min(99.0, float(health_potion.get("hp_threshold_pct", 70.0))))
    health_potion_cooldown_s = max(0.5, float(health_potion.get("cooldown_s", 3.0)))
    health_potion_check_interval_s = max(0.05, float(health_potion.get("check_interval_s", 0.1)))
    health_potion_hsv_low1 = parse_hsv_triplet(health_potion.get("hp_hsv_low"), (0, 50, 20))
    health_potion_hsv_high1 = parse_hsv_triplet(health_potion.get("hp_hsv_high"), (20, 255, 240))
    health_potion_hsv_low2 = parse_hsv_triplet(health_potion.get("hp_hsv_low2"), (160, 50, 20))
    health_potion_hsv_high2 = parse_hsv_triplet(health_potion.get("hp_hsv_high2"), (180, 255, 240))
    if health_potion_enabled and health_potion_region is None:
        print("[WARN] health_potion wlaczony, ale region jest nieprawidlowy -> feature off")
        health_potion_enabled = False
    print(
        "[INFO] input_actions "
        f"target_click={'on' if bool(click_button) else 'off'} "
        f"search_move={'on' if bool(search_forward_key) else 'off'} "
        f"search_zoom={'on' if search_zoom_out_enabled else 'off'} "
        f"search_rotate={'on' if search_rotate_enabled else 'off'} "
        f"attack={'on' if bool(attack_key) else 'off'} "
        f"skills={'on' if bool(skill_keys) else 'off'}"
    )
    if skill_keys:
        print(
            "[INFO] skill_cast "
            f"mode={'hold' if skill_use_key_down_up else 'press'} "
            f"count={skill_press_count} hold={skill_press_hold_s:.3f}s gap={skill_press_gap_s:.3f}s"
        )
    if auto_keys_enabled and auto_key_schedule:
        auto_keys_summary = ", ".join(f"{key}:{interval:.2f}s" for key, interval in auto_key_schedule)
        print(f"[INFO] auto_keys enabled=on schedule={auto_keys_summary}")
        print(
            "[INFO] auto_key_cast "
            f"mode={'hold' if auto_key_use_key_down_up else 'press'} "
            f"count={auto_key_press_count} hold={auto_key_press_hold_s:.3f}s gap={auto_key_press_gap_s:.3f}s"
        )
        if controller is not None and controller.click_backend_name == "arduino":
            kbd_supported = False
            click_mod = getattr(controller, "click_module", None)
            if click_mod is not None and hasattr(click_mod, "is_keyboard_supported"):
                try:
                    kbd_supported = bool(click_mod.is_keyboard_supported())
                except Exception:
                    kbd_supported = False
            if not kbd_supported:
                print("[WARN] auto_keys: Arduino keyboard unsupported. Wgraj szkic z Keyboard.h (KPRESS/KDOWN/KUP).")
    else:
        print("[INFO] auto_keys enabled=off")
    print(
        "[INFO] targeting "
        f"offset=({click_target_offset_x_px},{click_target_offset_y_px}) "
        f"lock_target={'on' if lock_target_enabled else 'off'} "
        f"strict_lock={'on' if strict_lock_target else 'off'} "
        f"prefer_center={'on' if prefer_center_target else 'off'} "
        f"near_priority={'on' if near_player_priority_enabled else 'off'} "
        f"near_grace={near_player_priority_grace_s:.2f}s "
        f"lock_timeout={lock_lost_timeout_s:.2f}s "
        f"switch_grace={lock_switch_grace_s:.2f}s "
        f"reacquire_radius={lock_reacquire_radius_px:.0f}px "
        f"far_switch_delta={lock_far_switch_delta_px:.0f}px"
    )
    print(
        "[INFO] click_timing "
        f"interval={click_target_interval_s:.2f}s "
        f"click_on_lock={'on' if click_on_lock_acquire else 'off'} "
        f"target_hold={target_switch_min_hold_s:.2f}s "
        f"stable_frames={click_min_stable_frames} "
        f"stable_radius={click_stability_radius_px:.0f}px "
        f"move_settle={click_move_settle_s:.3f}s "
        f"reaim_before_click={'on' if click_reaim_before_press else 'off'} "
        f"prediction={'on' if click_prediction_enabled else 'off'} "
        f"lead={click_prediction_lead_s:.2f}s "
        f"max_shift={click_prediction_max_px:.0f}px "
        f"pred_center_limit={click_prediction_center_limit_px:.0f}px"
    )
    print(
        "[INFO] item_picker "
        f"enabled={'on' if item_pick_enabled else 'off'} "
        f"items={len(item_targets)} "
        f"detect_delay={item_pick_detect_delay_s:.2f}s "
        f"mode={'key_z_spam' if item_pick_with_key_z else f'click_{item_pick_button}'} "
        f"z_interval={item_pick_key_z_interval_s:.2f}s "
        f"move_settle={item_pick_move_settle_s:.3f}s "
        f"before_new_target={'on' if item_pick_before_new_target else 'off'} "
        f"offset=({item_pick_offset_x_px},{item_pick_offset_y_px})"
    )
    print(
        "[INFO] auto_respawn "
        f"enabled={'on' if auto_respawn_enabled else 'off'} "
        f"templates={len(auto_respawn_templates)} "
        f"threshold={auto_respawn_threshold:.2f} "
        f"click_delay={auto_respawn_click_delay_s:.2f}s "
        f"post_pause={auto_respawn_post_pause_s:.2f}s"
    )
    if player_anchor_enabled:
        print(
            "[INFO] player_anchor "
            f"enabled=on templates={len(player_anchor_templates)} "
            f"threshold={player_anchor_threshold:.2f} "
            f"scan_delay_after_lost={player_anchor_scan_delay_s:.2f}s "
            f"scan_max={player_anchor_scan_max_duration_s:.1f}s "
            f"after_target_lost={player_anchor_after_target_lost_s:.2f}s "
            f"scan_relax={player_anchor_scan_threshold_relax:.2f} "
            f"scan_rotate(interval={player_anchor_scan_rotate_interval_s:.2f}s "
            f"dx={player_anchor_scan_rotate_dx_px} dy={player_anchor_scan_rotate_dy_px} "
            f"hold={player_anchor_scan_rotate_hold_s:.2f}s) "
            f"return_on_no_target={'on' if player_anchor_return_on_no_target else 'off'} "
            f"return_after={player_anchor_return_no_target_s:.2f}s "
            f"return_cooldown={player_anchor_return_click_cooldown_s:.2f}s "
            f"return_pause={player_anchor_return_pause_s:.2f}s "
            f"hunt={'on' if player_anchor_hunt_enabled else 'off'} "
            f"hunt_interval={player_anchor_hunt_interval_s:.2f}s "
            f"hunt_dx={player_anchor_hunt_dx_px} hunt_dy={player_anchor_hunt_dy_px} "
            f"hunt_hold={player_anchor_hunt_hold_s:.2f}s "
            f"hunt_rotation={player_anchor_hunt_full_rotation_px:.0f}px "
            f"hunt_pitch_up_dy={player_anchor_hunt_pitch_up_dy_px}px "
            f"resume_pause={player_anchor_resume_pause_s:.2f}s "
            f"keep_visible={'on' if player_anchor_keep_visible_enabled else 'off'} "
            f"keep_missing_after={player_anchor_keep_visible_missing_after_s:.2f}s "
            f"keep_rotate(interval={player_anchor_keep_visible_rotate_interval_s:.2f}s "
            f"dx={player_anchor_keep_visible_rotate_dx_px} "
            f"dy={player_anchor_keep_visible_rotate_dy_px} "
            f"hold={player_anchor_keep_visible_rotate_hold_s:.2f}s "
            f"flip_every={player_anchor_keep_visible_vertical_flip_every}) "
            f"keep_track={'on' if player_anchor_keep_visible_track_enabled else 'off'} "
            f"track_interval={player_anchor_keep_visible_track_interval_s:.2f}s "
            f"track_target=({player_anchor_keep_visible_target_x_ratio:.2f},"
            f"{player_anchor_keep_visible_target_y_ratio:.2f}) "
            f"track_deadzone=({player_anchor_keep_visible_deadzone_x_px},"
            f"{player_anchor_keep_visible_deadzone_y_px}) "
            f"track_gain=({player_anchor_keep_visible_track_gain_x:.2f},"
            f"{player_anchor_keep_visible_track_gain_y:.2f}) "
            f"track_max=({player_anchor_keep_visible_track_max_dx_px},"
            f"{player_anchor_keep_visible_track_max_dy_px}) "
            f"track_hold={player_anchor_keep_visible_track_hold_s:.2f}s "
            f"track_invert=({int(player_anchor_keep_visible_track_invert_x)},"
            f"{int(player_anchor_keep_visible_track_invert_y)}) "
            f"multiscale={'on' if player_anchor_multiscale else 'off'} "
            f"button={player_anchor_click_button} "
            f"offset=({player_anchor_click_offset_x_px},{player_anchor_click_offset_y_px}) "
            f"below={player_anchor_click_below_px}px"
        )
    else:
        print("[INFO] player_anchor enabled=off")
    print(
        "[INFO] search_patrol "
        f"forward={search_forward_key} "
        f"continuous_forward={'on' if search_forward_continuous else 'off'} "
        f"move_interval={search_forward_interval_s:.2f}s hold={search_forward_hold_s:.2f}s "
        f"scan_before_move={search_scan_after_s:.2f}s "
        f"full_turn_first={'on' if search_scan_full_turn_effective else 'off'} "
        f"full_turn_px={search_scan_full_rotation_px:.0f} "
        f"scan_speed_x={search_scan_speed_multiplier:.2f} "
        f"zoom={'on' if search_zoom_out_enabled else 'off'} step={search_zoom_step} "
        f"zoom_interval={search_zoom_interval_s:.2f}s "
        f"zoom_start_after={search_zoom_start_after_s:.2f}s "
        f"zoom_max_steps={'inf' if search_zoom_max_steps_per_search <= 0 else search_zoom_max_steps_per_search} "
        f"rotate={'on' if search_rotate_enabled else 'off'} "
        f"btn={search_rotate_button} dx={search_rotate_dx_px} dy={search_rotate_dy_px} "
        f"rotate_interval={search_rotate_interval_s:.2f}s "
        f"rotate_smooth_steps={search_rotate_smooth_steps} "
        f"rotate_step_delay={search_rotate_smooth_step_delay_s:.3f}s "
        f"rotate_max_step_px={search_rotate_max_step_px} "
        f"rotate_max_action_px={search_rotate_max_action_px} "
        f"vert={'on' if search_rotate_vertical_enabled else 'off'} "
        f"vert_dy={search_rotate_vertical_dy_px} "
        f"vert_up_only={'on' if search_rotate_vertical_up_only else 'off'} "
        f"vert_flip_every={search_rotate_vertical_flip_every} "
        f"vert_after={search_rotate_vertical_after_s:.2f}s"
    )
    if minimap_enabled and minimap_region is not None:
        print(
            "[INFO] minimap_tracker "
            f"region=({minimap_region['left']},{minimap_region['top']},{minimap_region['width']},{minimap_region['height']}) "
            f"hsv_low={minimap_player_hsv_low} hsv_high={minimap_player_hsv_high} "
            f"lost_timeout={minimap_lost_timeout_s:.2f}s "
            f"stuck_timeout={minimap_stuck_timeout_s:.2f}s "
            f"stuck_dist={minimap_stuck_distance_px:.1f}px "
            f"grace_no_target={minimap_turnaround_no_target_grace_s:.2f}s "
            f"recover_freeze={minimap_recover_freeze_s:.2f}s "
            f"enforce_farm={'on' if minimap_enforce_farm_area else 'off'} "
            f"restrict_to_prox={'on' if minimap_restrict_to_proximity_region else 'off'} "
            f"fallback_target_max_dist={minimap_fallback_target_max_distance_px:.0f}px "
            f"turn_dx={minimap_turnaround_rotate_dx_px} forward={minimap_turnaround_forward_s:.2f}s"
        )
    else:
        print("[INFO] minimap_tracker disabled")
    print(
        "[INFO] anti_stuck "
        f"enabled={'on' if anti_stuck_enabled else 'off'} "
        f"mode={anti_stuck_mode} "
        f"check={anti_stuck_check_interval_s:.2f}s "
        f"diff<{anti_stuck_diff_threshold:.2f} "
        f"timeout={anti_stuck_timeout_s:.2f}s "
        f"arm_after_move={anti_stuck_arm_after_move_s:.2f}s"
    )
    if proximity_combat_enabled and proximity_combat_region is not None:
        print(
            "[INFO] proximity_combat "
            f"enabled=on key={proximity_hold_key} min_matches={proximity_trigger_min_matches} "
            f"only_with_movement={'on' if proximity_only_with_movement else 'off'} "
            f"release_delay={proximity_release_delay_s:.2f}s "
            f"orbit={'on' if proximity_orbit_enabled else 'off'} "
            f"orbit_keys={','.join(proximity_orbit_keys)} "
            f"orbit_interval={proximity_orbit_interval_s:.2f}s hold={proximity_orbit_hold_s:.2f}s "
            f"region=({proximity_combat_region['left']},{proximity_combat_region['top']},"
            f"{proximity_combat_region['width']},{proximity_combat_region['height']})"
        )
    else:
        print("[INFO] proximity_combat enabled=off")
    print(
        "[INFO] health_potion "
        f"enabled={'on' if health_potion_enabled else 'off'} "
        f"key={health_potion_key} threshold={health_potion_threshold_pct:.1f}% "
        f"cooldown={health_potion_cooldown_s:.2f}s check={health_potion_check_interval_s:.2f}s"
    )
    if show_preview and click_marker_ttl_s > 0:
        print(
            "[INFO] preview_click_markers "
            f"ttl={click_marker_ttl_s:.2f}s max={click_marker_max}"
        )
    if ignore_top_px > 0:
        print(f"[INFO] detection_filter ignore_top_px={ignore_top_px}")
    if target_fps > 0:
        print(f"[INFO] pacing target_fps={target_fps:.1f}")

    state = "SEARCH"
    skill_index = 0
    search_rotate_dir = 1
    search_state_started_ts = time.perf_counter()
    search_scan_started = False
    search_scan_progress_px = 0.0
    fast_scan_active = False
    fast_scan_prev = False
    search_forward_held = False
    last_best_center_local: tuple[int, int] | None = None
    best_center_stable_frames = 0
    locked_target_name: str | None = None
    locked_target_center_local: tuple[int, int] | None = None
    locked_target_center_ts = 0.0
    locked_target_velocity_local: tuple[float, float] = (0.0, 0.0)
    locked_target_last_seen = 0.0
    lock_just_acquired = False
    click_markers: list[tuple[int, int, str, float]] = []

    last_seen_target = 0.0
    last_target_click = 0.0
    target_switch_block_until_ts = 0.0
    last_attack = 0.0
    last_skill = 0.0
    auto_key_next_due: dict[str, float] = {}
    last_search_move = 0.0
    last_search_zoom = 0.0
    search_zoom_steps_in_state = 0
    search_zoom_limit_logged = False
    last_search_rotate = 0.0
    search_rotate_vertical_dir = 1
    search_rotate_vertical_step_idx = 0
    anchor_hunt_phase_idx = 0
    anchor_hunt_phase_progress_px = 0.0
    anchor_hunt_pending_pitch_dy_px = 0
    anchor_hunt_prev = False
    near_player_priority_last_seen_ts = time.perf_counter()
    near_player_priority_wait_prev = False
    last_item_pick = 0.0
    last_z_press = 0.0
    item_first_detected_ts = 0.0
    item_clicked_this_appearance = False
    minimap_marker_local: tuple[float, float] | None = None
    minimap_heading_local: tuple[float, float] | None = None
    minimap_last_seen_ts = 0.0
    minimap_last_motion_check_ts = 0.0
    minimap_last_motion_point: tuple[float, float] | None = None
    minimap_stuck_since_ts = 0.0
    minimap_lost_since_ts = 0.0
    minimap_turnaround_dir = 1
    last_minimap_turnaround_ts = -9999.0
    minimap_prev_visible = False
    minimap_prev_stuck = False
    minimap_prev_zone_lost = False
    target_search_freeze_until_ts = 0.0
    target_search_frozen_prev = False
    anti_stuck_prev_small: np.ndarray | None = None
    anti_stuck_last_check_ts = 0.0
    anti_stuck_still_since_ts = 0.0
    anti_stuck_prev_flag = False
    search_move_started_ts = 0.0
    last_search_move_attempt_ts = 0.0
    proximity_attack_held = False
    proximity_orbit_last_step_ts = 0.0
    proximity_orbit_index = 0
    proximity_last_active_ts = 0.0
    auto_respawn_visible_since_ts = 0.0
    auto_respawn_clicked_this_appearance = False
    auto_respawn_wait_hide_after_click = False
    auto_respawn_pause_until_ts = 0.0
    player_anchor_visible_since_ts = 0.0
    player_anchor_lost_since_ts = 0.0
    player_anchor_scan_armed = False
    player_anchor_priority_active = False
    player_anchor_scan_started_ts = 0.0
    player_anchor_retry_ready_ts = 0.0
    player_anchor_prev_visible = False
    player_anchor_scan_prev = False
    player_anchor_wait_clear_prev = False
    player_anchor_resume_pause_until_ts = 0.0
    player_anchor_last_return_click_ts = -9999.0
    player_anchor_score_debug_last_ts = -9999.0
    last_anchor_keep_visible_rotate_ts = 0.0
    last_anchor_keep_visible_track_ts = 0.0
    anchor_keep_visible_horizontal_dir = 1
    anchor_keep_visible_vertical_dir = 1
    anchor_keep_visible_vertical_step_idx = 0
    anchor_keep_visible_prev_active = False
    anchor_keep_visible_track_prev_active = False
    last_hp_potion_ts = 0.0
    last_hp_check_ts = 0.0
    current_hp_pct = 100.0
    _hp_hsv_low1 = np.array(health_potion_hsv_low1, dtype=np.uint8)
    _hp_hsv_high1 = np.array(health_potion_hsv_high1, dtype=np.uint8)
    _hp_hsv_low2 = np.array(health_potion_hsv_low2, dtype=np.uint8)
    _hp_hsv_high2 = np.array(health_potion_hsv_high2, dtype=np.uint8)

    frame_count = 0
    t0 = time.perf_counter()
    if auto_keys_enabled and auto_key_schedule:
        for _auto_key_name, _auto_key_interval_s in auto_key_schedule:
            auto_key_next_due[_auto_key_name] = t0
    last_fps_log = t0
    last_input_error_log = -9999.0
    input_error_log_cooldown_s = 2.0

    def run_input_action(now_ts: float, action: str, fn: Any) -> bool:
        nonlocal last_input_error_log
        if preview_only:
            return False
        if controller is None:
            return False
        try:
            fn()
            return True
        except Exception as exc:
            if now_ts - last_input_error_log >= input_error_log_cooldown_s:
                print(f"[WARN] Input action failed ({action}): {exc}")
                last_input_error_log = now_ts
            return False

    def add_click_marker(local_x: int, local_y: int, marker_kind: str, now_ts: float) -> None:
        if not show_preview or click_marker_ttl_s <= 0:
            return
        lx = max(0, min(region["width"] - 1, int(local_x)))
        ly = max(0, min(region["height"] - 1, int(local_y)))
        click_markers.append((lx, ly, marker_kind, now_ts))
        if len(click_markers) > click_marker_max:
            del click_markers[: len(click_markers) - click_marker_max]

    def click_at_abs(
        abs_x: int,
        abs_y: int,
        button: str,
        hold_s: float,
        move_settle_s: float,
    ) -> None:
        if controller is None:
            return
        # Force explicit move -> settle -> click ordering for Arduino path.
        if controller.click_backend_name == "arduino":
            controller.move_to(abs_x, abs_y)
            if click_reaim_before_press:
                half_settle = move_settle_s * 0.5
                if half_settle > 0:
                    time.sleep(half_settle)
                controller.move_to(abs_x, abs_y)
                if half_settle > 0:
                    time.sleep(half_settle)
            elif move_settle_s > 0:
                time.sleep(move_settle_s)
            controller.click(button=button, hold_s=hold_s)
            return
        controller.click(x=abs_x, y=abs_y, button=button, hold_s=hold_s)

    def run_camera_drag(
        now_ts: float,
        action: str,
        rotate_dx: int,
        rotate_dy: int,
        *,
        hold_s: float,
        button: str | None = None,
    ) -> bool:
        if controller is None:
            return False
        drag_button = (button or search_rotate_button).strip().lower()
        if drag_button not in {"left", "right", "middle"}:
            return False
        rotate_dx = int(
            max(
                -search_rotate_max_action_px,
                min(search_rotate_max_action_px, int(rotate_dx)),
            )
        )
        rotate_dy = int(
            max(
                -search_rotate_max_action_px,
                min(search_rotate_max_action_px, int(rotate_dy)),
            )
        )
        if rotate_dx == 0 and rotate_dy == 0:
            return False
        cam_abs_x = region["left"] + (region["width"] // 2)
        cam_abs_y = region["top"] + (region["height"] // 2)
        max_step_axis = max(abs(rotate_dx), abs(rotate_dy))
        rotate_steps = max(
            search_rotate_smooth_steps,
            int(math.ceil(max_step_axis / max(1, search_rotate_max_step_px))),
        )

        def _rotate_camera() -> None:
            if controller.click_backend_name != "arduino":
                controller.move_to(cam_abs_x, cam_abs_y)
            controller.mouse_down(drag_button)
            try:
                time.sleep(0.01)
                prev_x = 0
                prev_y = 0
                for step_idx in range(1, rotate_steps + 1):
                    target_x = int(round((rotate_dx * step_idx) / rotate_steps))
                    target_y = int(round((rotate_dy * step_idx) / rotate_steps))
                    step_dx = target_x - prev_x
                    step_dy = target_y - prev_y
                    prev_x = target_x
                    prev_y = target_y
                    if step_dx != 0 or step_dy != 0:
                        controller.move_rel(step_dx, step_dy)
                    if (
                        search_rotate_smooth_step_delay_s > 0
                        and step_idx < rotate_steps
                    ):
                        time.sleep(search_rotate_smooth_step_delay_s)
                if hold_s > 0:
                    time.sleep(hold_s)
            finally:
                controller.mouse_up(drag_button)
                if controller.click_backend_name != "arduino":
                    controller.move_to(cam_abs_x, cam_abs_y)

        return run_input_action(now_ts, action, _rotate_camera)

    def do_minimap_turnaround(now_ts: float, reason: str) -> bool:
        nonlocal search_forward_held
        nonlocal search_state_started_ts
        nonlocal search_scan_started
        nonlocal search_scan_progress_px
        nonlocal minimap_turnaround_dir
        nonlocal minimap_stuck_since_ts
        nonlocal minimap_lost_since_ts
        nonlocal last_minimap_turnaround_ts
        nonlocal target_search_freeze_until_ts
        nonlocal anti_stuck_prev_small
        nonlocal anti_stuck_last_check_ts
        nonlocal anti_stuck_still_since_ts
        nonlocal anti_stuck_prev_flag
        nonlocal search_move_started_ts
        nonlocal last_search_move_attempt_ts
        nonlocal proximity_attack_held
        nonlocal proximity_orbit_last_step_ts
        nonlocal proximity_orbit_index
        if controller is None:
            return False
        if now_ts - last_minimap_turnaround_ts < minimap_turnaround_cooldown_s:
            return False
        rotate_dx = int(minimap_turnaround_rotate_dx_px * minimap_turnaround_dir)
        rotate_dy = int(minimap_turnaround_rotate_dy_px)
        cam_abs_x = region["left"] + (region["width"] // 2)
        cam_abs_y = region["top"] + (region["height"] // 2)

        def _turnaround_action() -> None:
            if proximity_attack_held and proximity_hold_key:
                controller.key_up(proximity_hold_key)
            if search_forward_held and search_forward_key:
                controller.key_up(search_forward_key)
            if controller.click_backend_name != "arduino":
                controller.move_to(cam_abs_x, cam_abs_y)
            controller.mouse_down(minimap_turnaround_button)
            try:
                time.sleep(0.01)
                controller.move_rel(rotate_dx, rotate_dy)
                if minimap_turnaround_rotate_hold_s > 0:
                    time.sleep(minimap_turnaround_rotate_hold_s)
            finally:
                controller.mouse_up(minimap_turnaround_button)
                if controller.click_backend_name != "arduino":
                    controller.move_to(cam_abs_x, cam_abs_y)
            if search_forward_key and minimap_turnaround_forward_s > 0:
                controller.key_down(search_forward_key)
                try:
                    time.sleep(minimap_turnaround_forward_s)
                finally:
                    controller.key_up(search_forward_key)

        if run_input_action(now_ts, f"minimap_turnaround_{reason}", _turnaround_action):
            freeze_for_s = max(minimap_recover_freeze_s, minimap_turnaround_forward_s + 0.25)
            target_search_freeze_until_ts = now_ts + freeze_for_s
            search_forward_held = False
            search_state_started_ts = now_ts
            search_scan_started = False
            search_scan_progress_px = 0.0
            minimap_turnaround_dir *= -1
            minimap_stuck_since_ts = 0.0
            minimap_lost_since_ts = 0.0
            last_minimap_turnaround_ts = now_ts
            anti_stuck_prev_small = None
            anti_stuck_last_check_ts = 0.0
            anti_stuck_still_since_ts = 0.0
            anti_stuck_prev_flag = False
            search_move_started_ts = 0.0
            last_search_move_attempt_ts = 0.0
            proximity_attack_held = False
            proximity_orbit_last_step_ts = 0.0
            proximity_orbit_index = 0
            print(
                "[NAV] minimap_turnaround "
                f"reason={reason} dx={rotate_dx} dy={rotate_dy} "
                f"run={minimap_turnaround_forward_s:.2f}s "
                f"freeze_target_search={freeze_for_s:.2f}s"
            )
            return True
        return False

    def run_proximity_orbit_step(now_ts: float, state_tag: str) -> bool:
        nonlocal proximity_orbit_last_step_ts
        nonlocal proximity_orbit_index
        if controller is None:
            return False
        if not proximity_orbit_enabled or not proximity_orbit_keys:
            return False
        if now_ts - proximity_orbit_last_step_ts < proximity_orbit_interval_s:
            return False
        orbit_key = proximity_orbit_keys[proximity_orbit_index % len(proximity_orbit_keys)]

        def _orbit_step() -> None:
            controller.key_down(orbit_key)
            try:
                if proximity_orbit_hold_s > 0:
                    time.sleep(proximity_orbit_hold_s)
            finally:
                controller.key_up(orbit_key)

        if run_input_action(now_ts, f"proximity_orbit_{state_tag}", _orbit_step):
            proximity_orbit_last_step_ts = now_ts
            proximity_orbit_index += 1
            print(f"[INPUT] proximity orbit {orbit_key} state={state_tag}")
            return True
        return False

    def apply_ignore_top_filter(match_list: list[MatchResult]) -> list[MatchResult]:
        if ignore_top_px <= 0 or not match_list:
            return match_list
        filtered: list[MatchResult] = []
        for match in match_list:
            cy_local = int(match.top_left[1] + match.height * 0.5)
            if cy_local >= ignore_top_px:
                filtered.append(match)
        return filtered

    try:
        with mss.mss() as sct:
            while True:
                frame_loop_started_ts = time.perf_counter()
                now = frame_loop_started_ts
                target_search_frozen = bool(now < target_search_freeze_until_ts)
                if target_search_frozen != target_search_frozen_prev:
                    target_search_frozen_prev = target_search_frozen
                    print(
                        "[SEARCH] "
                        f"target_freeze={'on' if target_search_frozen else 'off'}"
                    )
                grab = sct.grab(region)
                frame = np.array(grab)
                frame_bgr = cv2.cvtColor(frame, cv2.COLOR_BGRA2BGR)
                frame_gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)
                minimap_zone_lost = False
                minimap_stuck_now = False
                minimap_heading_local = None
                if minimap_enabled and minimap_region is not None:
                    minimap_grab = sct.grab(minimap_region)
                    minimap_frame = np.array(minimap_grab)
                    minimap_bgr = cv2.cvtColor(minimap_frame, cv2.COLOR_BGRA2BGR)
                    minimap_pose = detect_minimap_player_pose(
                        minimap_bgr,
                        hsv_low=minimap_player_hsv_low,
                        hsv_high=minimap_player_hsv_high,
                        min_area_px=minimap_player_min_area_px,
                        max_area_px=minimap_player_max_area_px,
                        heading_tip_ratio=minimap_heading_tip_ratio,
                    )
                    minimap_marker_local = minimap_pose[0] if minimap_pose is not None else None
                    minimap_heading_local = minimap_pose[1] if minimap_pose is not None else None
                    marker_visible = minimap_marker_local is not None
                    if marker_visible:
                        minimap_last_seen_ts = now
                        minimap_lost_since_ts = 0.0
                        if minimap_last_motion_point is None:
                            minimap_last_motion_point = minimap_marker_local
                            minimap_last_motion_check_ts = now
                            minimap_stuck_since_ts = 0.0
                        elif now - minimap_last_motion_check_ts >= minimap_stuck_check_interval_s:
                            move_dist = math.hypot(
                                minimap_marker_local[0] - minimap_last_motion_point[0],
                                minimap_marker_local[1] - minimap_last_motion_point[1],
                            )
                            if move_dist <= minimap_stuck_distance_px:
                                if minimap_stuck_since_ts <= 0.0:
                                    minimap_stuck_since_ts = now
                            else:
                                minimap_stuck_since_ts = 0.0
                            minimap_last_motion_point = minimap_marker_local
                            minimap_last_motion_check_ts = now
                    else:
                        if minimap_lost_since_ts <= 0.0:
                            minimap_lost_since_ts = now
                        minimap_last_motion_point = None
                        minimap_last_motion_check_ts = now
                        minimap_stuck_since_ts = 0.0
                    minimap_stuck_now = bool(
                        marker_visible
                        and minimap_stuck_since_ts > 0.0
                        and now - minimap_stuck_since_ts >= minimap_stuck_timeout_s
                    )
                    if minimap_disable_stuck_during_engage:
                        in_combat_context = bool(
                            state == "ENGAGE"
                            or locked_target_name is not None
                            or (now - last_seen_target) <= hold_target_timeout_s
                        )
                        if in_combat_context:
                            minimap_stuck_since_ts = 0.0
                            minimap_stuck_now = False
                    if marker_visible != minimap_prev_visible:
                        minimap_prev_visible = marker_visible
                        print(
                            "[MINIMAP] "
                            f"marker={'visible' if marker_visible else 'lost'}"
                        )
                    if minimap_zone_lost != minimap_prev_zone_lost:
                        minimap_prev_zone_lost = minimap_zone_lost
                    if minimap_stuck_now != minimap_prev_stuck:
                        minimap_prev_stuck = minimap_stuck_now
                        print(
                            "[MINIMAP] "
                            f"stuck={'yes' if minimap_stuck_now else 'no'}"
                        )
                else:
                    minimap_marker_local = None

                # Legacy "stay in area" logic removed: ignore outside-zone state.
                minimap_zone_lost = False

                auto_respawn_match: MatchResult | None = None
                if auto_respawn_enabled and auto_respawn_templates:
                    auto_respawn_match = find_best_template_match(
                        frame_gray,
                        auto_respawn_templates,
                        match_name="Respawn",
                        threshold=auto_respawn_threshold,
                    )
                if auto_respawn_match is not None:
                    if auto_respawn_visible_since_ts <= 0.0:
                        auto_respawn_visible_since_ts = now
                        auto_respawn_clicked_this_appearance = False
                        auto_respawn_wait_hide_after_click = False
                        print(f"[RESPAWN] detected score={auto_respawn_match.score:.3f}")
                else:
                    if auto_respawn_wait_hide_after_click:
                        auto_respawn_wait_hide_after_click = False
                        if auto_respawn_post_pause_s > 0:
                            auto_respawn_pause_until_ts = max(
                                auto_respawn_pause_until_ts,
                                now + auto_respawn_post_pause_s,
                            )
                            target_search_freeze_until_ts = max(
                                target_search_freeze_until_ts,
                                auto_respawn_pause_until_ts,
                            )
                            print(
                                "[RESPAWN] post_pause "
                                f"{auto_respawn_post_pause_s:.2f}s"
                            )
                    if auto_respawn_visible_since_ts > 0.0:
                        auto_respawn_visible_since_ts = 0.0
                        auto_respawn_clicked_this_appearance = False
                        print("[RESPAWN] screen_hidden")
                auto_respawn_dialog_active = bool(auto_respawn_match is not None)
                auto_respawn_pause_active = bool(now < auto_respawn_pause_until_ts)
                auto_respawn_block_actions = bool(
                    auto_respawn_dialog_active or auto_respawn_pause_active
                )
                player_anchor_match: MatchResult | None = None
                player_anchor_candidate: MatchResult | None = None
                anchor_scan_window_active = bool(
                    player_anchor_enabled
                    and player_anchor_priority_active
                    and player_anchor_scan_armed
                )
                player_anchor_effective_threshold = player_anchor_threshold
                if anchor_scan_window_active:
                    player_anchor_effective_threshold = max(
                        0.20,
                        player_anchor_threshold - player_anchor_scan_threshold_relax,
                    )
                if player_anchor_enabled and player_anchor_templates and not auto_respawn_block_actions:
                    player_anchor_candidate = find_best_template_match(
                        frame_gray,
                        player_anchor_templates,
                        match_name="PlayerAnchor",
                        threshold=None,
                    )
                    if (
                        player_anchor_candidate is not None
                        and player_anchor_candidate.score >= player_anchor_effective_threshold
                    ):
                        player_anchor_match = player_anchor_candidate
                player_anchor_visible = bool(player_anchor_match is not None)
                if player_anchor_enabled:
                    if (
                        anchor_scan_window_active
                        and player_anchor_candidate is not None
                        and player_anchor_match is None
                        and now - player_anchor_score_debug_last_ts >= 1.0
                    ):
                        player_anchor_score_debug_last_ts = now
                        print(
                            "[ANCHOR] candidate "
                            f"score={player_anchor_candidate.score:.3f} "
                            f"threshold={player_anchor_effective_threshold:.3f}"
                        )
                    anchor_lost_transition = bool(player_anchor_prev_visible and (not player_anchor_visible))
                    if player_anchor_visible:
                        if player_anchor_visible_since_ts <= 0.0:
                            player_anchor_visible_since_ts = now
                        player_anchor_resume_pause_until_ts = 0.0
                        player_anchor_lost_since_ts = 0.0
                        player_anchor_retry_ready_ts = 0.0
                    else:
                        if player_anchor_visible_since_ts > 0.0:
                            player_anchor_visible_since_ts = 0.0
                        if anchor_lost_transition:
                            player_anchor_priority_active = True
                            player_anchor_lost_since_ts = now
                            player_anchor_retry_ready_ts = 0.0
                            if not player_anchor_scan_armed:
                                print(
                                    "[ANCHOR] countdown_start "
                                    f"delay={player_anchor_scan_delay_s:.2f}s"
                                )
                        if (
                            (not player_anchor_priority_active)
                            and player_anchor_retry_ready_ts > 0.0
                            and now >= player_anchor_retry_ready_ts
                        ):
                            player_anchor_priority_active = True
                            player_anchor_scan_armed = True
                            player_anchor_lost_since_ts = now
                            player_anchor_retry_ready_ts = 0.0
                            print("[ANCHOR] retry_due -> scan=on")
                        if (
                            player_anchor_priority_active
                            and
                            (not player_anchor_scan_armed)
                            and player_anchor_lost_since_ts > 0.0
                            and now - player_anchor_lost_since_ts >= player_anchor_scan_delay_s
                        ):
                            player_anchor_scan_armed = True
                            print("[ANCHOR] countdown_done -> scan=on")
                        if (
                            player_anchor_keep_visible_enabled
                            and (not player_anchor_visible)
                            and (not player_anchor_priority_active)
                        ):
                            player_anchor_priority_active = True
                            if player_anchor_lost_since_ts <= 0.0:
                                player_anchor_lost_since_ts = now
                            player_anchor_scan_armed = True
                            player_anchor_retry_ready_ts = 0.0
                            print("[ANCHOR] keep_visible -> priority_on")
                else:
                    player_anchor_visible_since_ts = 0.0
                    player_anchor_lost_since_ts = 0.0
                    player_anchor_scan_armed = False
                    player_anchor_priority_active = False
                    player_anchor_scan_started_ts = 0.0
                    player_anchor_retry_ready_ts = 0.0
                    player_anchor_wait_clear_prev = False
                    player_anchor_resume_pause_until_ts = 0.0
                if player_anchor_enabled and player_anchor_visible != player_anchor_prev_visible:
                    player_anchor_prev_visible = player_anchor_visible
                    if player_anchor_visible and player_anchor_match is not None:
                        print(f"[ANCHOR] detected score={player_anchor_match.score:.3f}")
                    else:
                        print("[ANCHOR] lost")

                if health_potion_enabled and health_potion_region is not None:
                    if now - last_hp_check_ts >= health_potion_check_interval_s:
                        last_hp_check_ts = now
                        hp_grab = sct.grab(health_potion_region)
                        hp_frame = np.array(hp_grab)
                        hp_bgr = cv2.cvtColor(hp_frame, cv2.COLOR_BGRA2BGR)
                        hp_hsv = cv2.cvtColor(hp_bgr, cv2.COLOR_BGR2HSV)
                        mask1 = cv2.inRange(hp_hsv, _hp_hsv_low1, _hp_hsv_high1)
                        mask2 = cv2.inRange(hp_hsv, _hp_hsv_low2, _hp_hsv_high2)
                        hp_mask = cv2.bitwise_or(mask1, mask2)
                        total_px = hp_mask.shape[0] * hp_mask.shape[1]
                        if total_px > 0:
                            red_px = int(np.count_nonzero(hp_mask))
                            prev_hp_pct = current_hp_pct
                            current_hp_pct = (red_px / total_px) * 100.0
                            if abs(current_hp_pct - prev_hp_pct) >= 2.0 or frame_count % 100 == 0:
                                print(f"[HP] {current_hp_pct:.1f}% (red_px={red_px}/{total_px})")
                            if (
                                current_hp_pct < health_potion_threshold_pct
                                and now - last_hp_potion_ts >= health_potion_cooldown_s
                            ):
                                _potion_key = health_potion_key
                                if run_input_action(now, "health_potion", lambda: controller.press(_potion_key)):
                                    last_hp_potion_ts = now
                                    print(
                                        f"[POTION] HP={current_hp_pct:.1f}% < {health_potion_threshold_pct:.1f}% "
                                        f"-> key={health_potion_key}"
                                    )

                matches: list[MatchResult]
                item_matches: list[MatchResult]
                if target_search_frozen or auto_respawn_block_actions:
                    matches = []
                    item_matches = []
                    best_item_match = None
                    item_first_detected_ts = 0.0
                    item_clicked_this_appearance = False
                else:
                    matches = find_target_matches(frame_gray, combat_targets, templates)
                    matches = apply_ignore_top_filter(matches)
                    item_matches = []
                    if item_pick_enabled and item_targets and item_templates:
                        item_matches = find_target_matches(frame_gray, item_targets, item_templates)
                        item_matches = apply_ignore_top_filter(item_matches)
                    best_item_match = item_matches[0] if item_matches else None
                    if best_item_match is None:
                        item_first_detected_ts = 0.0
                        item_clicked_this_appearance = False
                    else:
                        if item_clicked_this_appearance and now - last_item_pick >= item_pick_interval_s:
                            item_clicked_this_appearance = False
                        if item_first_detected_ts == 0.0:
                            item_first_detected_ts = now
                block_new_target_acquire = (
                    item_pick_enabled
                    and item_pick_before_new_target
                    and locked_target_name is None
                    and best_item_match is not None
                    and not matches
                )
                near_player_priority_waiting = False
                if target_search_frozen:
                    block_new_target_acquire = True
                if auto_respawn_block_actions:
                    block_new_target_acquire = True
                proximity_nearby_match_count = 0
                proximity_nearby_matches: list[MatchResult] = []
                if proximity_combat_region is not None and matches:
                    prox_left = proximity_combat_region["left"]
                    prox_top = proximity_combat_region["top"]
                    prox_right = prox_left + proximity_combat_region["width"]
                    prox_bottom = prox_top + proximity_combat_region["height"]
                    for near_match in matches:
                        # Use the same point model as click targeting (below label),
                        # not label center, so "near player" evaluation matches real action.
                        mx_local = int(near_match.top_left[0] + near_match.width * 0.5) + click_target_offset_x_px
                        my_local = int(near_match.top_left[1] + near_match.height) + click_target_offset_y_px
                        mx_local = max(0, min(region["width"] - 1, mx_local))
                        my_local = max(0, min(region["height"] - 1, my_local))
                        mx_abs = region["left"] + mx_local
                        my_abs = region["top"] + my_local
                        if prox_left <= mx_abs < prox_right and prox_top <= my_abs < prox_bottom:
                            proximity_nearby_match_count += 1
                            proximity_nearby_matches.append(near_match)
                if proximity_combat_enabled and proximity_nearby_match_count >= proximity_trigger_min_matches:
                    proximity_last_active_ts = now
                proximity_zone_active = bool(
                    proximity_combat_enabled
                    and (
                        proximity_nearby_match_count >= proximity_trigger_min_matches
                        or (
                            proximity_last_active_ts > 0.0
                            and now - proximity_last_active_ts <= proximity_release_delay_s
                        )
                    )
                )
                farm_candidate_matches: list[MatchResult] = matches
                anchor_lost_active = bool(
                    player_anchor_enabled
                    and player_anchor_priority_active
                    and (player_anchor_match is None)
                )
                anchor_combat_in_progress = bool(
                    (locked_target_name is not None)
                    or (state == "ENGAGE")
                    or (now - last_seen_target <= hold_target_timeout_s)
                )
                anchor_scan_ready = bool(
                    anchor_lost_active
                    and player_anchor_scan_armed
                    and proximity_nearby_match_count <= 0
                    and (not anchor_combat_in_progress)
                )
                anchor_wait_clear = bool(
                    anchor_lost_active
                    and player_anchor_scan_armed
                    and proximity_nearby_match_count > 0
                )
                if player_anchor_enabled and anchor_wait_clear != player_anchor_wait_clear_prev:
                    player_anchor_wait_clear_prev = anchor_wait_clear
                    if anchor_wait_clear:
                        print(f"[ANCHOR] scan_wait mobs_nearby={proximity_nearby_match_count}")
                    else:
                        print("[ANCHOR] scan_wait cleared")
                if minimap_enabled and minimap_enforce_farm_area:
                    if minimap_zone_lost:
                        farm_candidate_matches = []
                    elif minimap_restrict_to_proximity_region and proximity_combat_region is not None:
                        farm_candidate_matches = list(proximity_nearby_matches)
                    else:
                        focus_x_local, focus_y_local = compute_player_focus_local(
                            capture_region=region,
                            proximity_region=proximity_combat_region,
                        )
                        filtered_matches: list[MatchResult] = []
                        for candidate in matches:
                            cx_local = int(candidate.top_left[0] + candidate.width * 0.5) + click_target_offset_x_px
                            cy_local = int(candidate.top_left[1] + candidate.height) + click_target_offset_y_px
                            dist_to_focus = math.hypot(cx_local - focus_x_local, cy_local - focus_y_local)
                            if dist_to_focus <= minimap_fallback_target_max_distance_px:
                                filtered_matches.append(candidate)
                        farm_candidate_matches = filtered_matches
                if anchor_lost_active:
                    # After losing anchor, finish only mobs already near the player.
                    farm_candidate_matches = [
                        m for m in farm_candidate_matches if m in proximity_nearby_matches
                    ]
                if near_player_priority_enabled and proximity_combat_region is not None:
                    nearby_candidates = [
                        m for m in farm_candidate_matches if m in proximity_nearby_matches
                    ]
                    if nearby_candidates:
                        near_player_priority_last_seen_ts = now
                        farm_candidate_matches = nearby_candidates
                        near_player_priority_waiting = False
                    else:
                        near_player_priority_waiting = bool(
                            now - near_player_priority_last_seen_ts < near_player_priority_grace_s
                        )
                        if near_player_priority_waiting:
                            farm_candidate_matches = []
                    if near_player_priority_waiting != near_player_priority_wait_prev:
                        near_player_priority_wait_prev = near_player_priority_waiting
                        print(
                            "[TARGET] near_priority_wait="
                            f"{'on' if near_player_priority_waiting else 'off'} "
                            f"grace={near_player_priority_grace_s:.2f}s"
                        )
                best_match: MatchResult | None = None
                if lock_target_enabled and locked_target_name:
                    effective_reacquire_radius_px = lock_reacquire_radius_px
                    if now < target_switch_block_until_ts:
                        # While committing to recently clicked target, keep tighter reacquire
                        # so we do not jump between nearby same-name mobs.
                        effective_reacquire_radius_px = min(
                            lock_reacquire_radius_px,
                            max(12.0, lock_reacquire_radius_px * 0.5),
                        )
                    locked_match = pick_locked_match(
                        matches=farm_candidate_matches,
                        locked_name=locked_target_name,
                        locked_center_local=locked_target_center_local,
                        reacquire_radius_px=effective_reacquire_radius_px,
                    )
                    # Prevent sticking to a far same-name mob when there are closer mobs
                    # already inside proximity zone.
                    if (
                        locked_match is not None
                        and proximity_nearby_matches
                        and locked_match not in proximity_nearby_matches
                    ):
                        locked_match = None
                    if (
                        locked_match is not None
                        and farm_candidate_matches
                        and now >= target_switch_block_until_ts
                    ):
                        focus_x_local, focus_y_local = compute_player_focus_local(
                            capture_region=region,
                            proximity_region=proximity_combat_region,
                        )
                        nearest_match = pick_match_closest_to_point(
                            farm_candidate_matches,
                            point_x=focus_x_local,
                            point_y=focus_y_local,
                            use_click_anchor=True,
                            click_offset_x_px=click_target_offset_x_px,
                            click_offset_y_px=click_target_offset_y_px,
                        )
                        if nearest_match is not None and nearest_match is not locked_match:
                            lcx = int(locked_match.top_left[0] + locked_match.width * 0.5) + click_target_offset_x_px
                            lcy = int(locked_match.top_left[1] + locked_match.height) + click_target_offset_y_px
                            ncx = int(nearest_match.top_left[0] + nearest_match.width * 0.5) + click_target_offset_x_px
                            ncy = int(nearest_match.top_left[1] + nearest_match.height) + click_target_offset_y_px
                            locked_dist = math.hypot(lcx - focus_x_local, lcy - focus_y_local)
                            nearest_dist = math.hypot(ncx - focus_x_local, ncy - focus_y_local)
                            if locked_dist - nearest_dist >= lock_far_switch_delta_px:
                                locked_match = None
                    if locked_match is not None:
                        best_match = locked_match
                        locked_target_last_seen = now
                        current_center_local = match_center_local(locked_match)
                        if locked_target_center_local is not None and locked_target_center_ts > 0:
                            dt = now - locked_target_center_ts
                            if 0.0 < dt <= 0.6:
                                raw_vx = (current_center_local[0] - locked_target_center_local[0]) / dt
                                raw_vy = (current_center_local[1] - locked_target_center_local[1]) / dt
                                # Smooth velocity to reduce jitter from template matching noise.
                                alpha = 0.35
                                prev_vx, prev_vy = locked_target_velocity_local
                                locked_target_velocity_local = (
                                    prev_vx * (1.0 - alpha) + raw_vx * alpha,
                                    prev_vy * (1.0 - alpha) + raw_vy * alpha,
                                )
                        locked_target_center_local = current_center_local
                        locked_target_center_ts = now
                    else:
                        # If locked target vanished but other candidates are visible,
                        # release lock faster to avoid "dead lock" and retarget sooner.
                        has_other_candidates = bool(farm_candidate_matches)
                        release_after_s = (
                            lock_switch_grace_s
                            if has_other_candidates
                            else lock_lost_timeout_s
                        )
                        if has_other_candidates and now < target_switch_block_until_ts:
                            # Keep current commitment window before switching to other visible targets.
                            pass
                        elif now - locked_target_last_seen > release_after_s:
                            reason = "switch" if has_other_candidates else "lost"
                            print(f"[LOCK] released target={locked_target_name} reason={reason}")
                            locked_target_name = None
                            locked_target_center_local = None
                            locked_target_center_ts = 0.0
                            locked_target_velocity_local = (0.0, 0.0)
                            lock_just_acquired = False
    
                allow_new_target_acquire = (
                    (not strict_lock_target) or (locked_target_name is None)
                )
                if now < target_switch_block_until_ts:
                    allow_new_target_acquire = False
                if best_match is None and farm_candidate_matches and not block_new_target_acquire and allow_new_target_acquire:
                    focus_x_local, focus_y_local = compute_player_focus_local(
                        capture_region=region,
                        proximity_region=proximity_combat_region,
                    )
                    allowed_proximity_matches = [
                        m for m in proximity_nearby_matches if m in farm_candidate_matches
                    ]
                    if proximity_combat_region is not None and allowed_proximity_matches:
                        best_match = pick_match_closest_to_point(
                            allowed_proximity_matches,
                            point_x=focus_x_local,
                            point_y=focus_y_local,
                            use_click_anchor=True,
                            click_offset_x_px=click_target_offset_x_px,
                            click_offset_y_px=click_target_offset_y_px,
                        )
                    elif prefer_center_target:
                        best_match = pick_match_closest_to_point(
                            farm_candidate_matches,
                            point_x=focus_x_local,
                            point_y=focus_y_local,
                            use_click_anchor=True,
                            click_offset_x_px=click_target_offset_x_px,
                            click_offset_y_px=click_target_offset_y_px,
                        )
                    else:
                        best_match = farm_candidate_matches[0]
                    if best_match is None:
                        best_match = farm_candidate_matches[0]
                    if lock_target_enabled and locked_target_name is None:
                        locked_target_name = best_match.name
                        locked_target_center_local = match_center_local(best_match)
                        locked_target_center_ts = now
                        locked_target_velocity_local = (0.0, 0.0)
                        locked_target_last_seen = now
                        lock_just_acquired = True
                        print(f"[LOCK] acquired target={locked_target_name}")

                if minimap_zone_lost and best_match is not None:
                    best_match = None
                if minimap_zone_lost and locked_target_name is not None:
                    print(f"[LOCK] released target={locked_target_name} reason=minimap_zone")
                    locked_target_name = None
                    locked_target_center_local = None
                    locked_target_center_ts = 0.0
                    locked_target_velocity_local = (0.0, 0.0)
                    lock_just_acquired = False
                if auto_respawn_block_actions and locked_target_name is not None:
                    print(f"[LOCK] released target={locked_target_name} reason=respawn")
                    locked_target_name = None
                    locked_target_center_local = None
                    locked_target_center_ts = 0.0
                    locked_target_velocity_local = (0.0, 0.0)
                    lock_just_acquired = False
                if show_only_best:
                    if best_match is not None:
                        display_matches = [best_match]
                    elif item_matches:
                        display_matches = [item_matches[0]]
                    elif player_anchor_match is not None:
                        display_matches = [player_anchor_match]
                    else:
                        display_matches = []
                else:
                    if best_match is not None:
                        display_matches = [best_match] + [match for match in matches if match is not best_match]
                    else:
                        display_matches = matches
                    if best_match is None and item_matches:
                        display_matches.extend(item_matches[:2])
                    if player_anchor_match is not None:
                        display_matches.append(player_anchor_match)
                if auto_respawn_match is not None:
                    display_matches = [auto_respawn_match]
    
                if best_match is not None:
                    state = "ENGAGE"
                    last_seen_target = now
                    if lock_target_enabled and locked_target_name is not None:
                        locked_target_last_seen = now
                    current_center_local = match_center_local(best_match)
                    if last_best_center_local is None:
                        best_center_stable_frames = 1
                    else:
                        center_shift = math.hypot(
                            current_center_local[0] - last_best_center_local[0],
                            current_center_local[1] - last_best_center_local[1],
                        )
                        if center_shift <= click_stability_radius_px:
                            best_center_stable_frames += 1
                        else:
                            best_center_stable_frames = 1
                    last_best_center_local = current_center_local
                    print(f"[DETECT] {best_match.name} score={best_match.score:.3f} matches={len(matches)}")

                else:
                    best_center_stable_frames = 0
                    last_best_center_local = None
                    keep_engage_for_lock = (
                        lock_target_enabled
                        and locked_target_name is not None
                        and now - locked_target_last_seen <= lock_lost_timeout_s
                        and not anchor_scan_ready
                    )
                    if keep_engage_for_lock or (state == "ENGAGE" and now - last_seen_target <= hold_target_timeout_s):
                        pass
                    else:
                        state = "SEARCH"
                if minimap_zone_lost:
                    state = "SEARCH"
                if target_search_frozen:
                    state = "SEARCH"
                if auto_respawn_pause_active:
                    state = "RESPAWN_PAUSE"
                if auto_respawn_dialog_active:
                    state = "RESPAWN"
    
                if state == "SEARCH":
                    search_elapsed = now - search_state_started_ts
                    if search_scan_full_turn_effective:
                        should_scan = bool(search_scan_progress_px < search_scan_full_rotation_px)
                    else:
                        should_scan = bool(search_scan_after_s > 0 and search_elapsed < search_scan_after_s)
                    if should_scan != search_scan_started:
                        search_scan_started = should_scan
                        if search_scan_started:
                            if search_scan_full_turn_effective:
                                progress_pct = min(
                                    100.0,
                                    (search_scan_progress_px / search_scan_full_rotation_px) * 100.0,
                                )
                                print(f"[SEARCH] scan_mode=on progress={progress_pct:.0f}%")
                            else:
                                print("[SEARCH] scan_mode=on")
                        else:
                            print("[SEARCH] scan_mode=off")
                    fast_scan_active = bool(fast_scan_after_s > 0 and search_elapsed >= fast_scan_after_s)
                    if fast_scan_active != fast_scan_prev:
                        fast_scan_prev = fast_scan_active
                        print(f"[SEARCH] fast_scan={'on' if fast_scan_active else 'off'} elapsed={search_elapsed:.1f}s")
                else:
                    search_state_started_ts = now
                    search_scan_started = False
                    search_scan_progress_px = 0.0
                    fast_scan_active = False
                    fast_scan_prev = False
                    search_zoom_steps_in_state = 0
                    search_zoom_limit_logged = False
                    anchor_hunt_phase_idx = 0
                    anchor_hunt_phase_progress_px = 0.0
                    anchor_hunt_pending_pitch_dy_px = 0
                    anchor_hunt_prev = False
    
                if controller is not None:
                    if state in {"RESPAWN", "RESPAWN_PAUSE"}:
                        if proximity_attack_held and proximity_hold_key:
                            if run_input_action(
                                now,
                                "respawn_release_proximity_hold",
                                lambda: controller.key_up(proximity_hold_key),
                            ):
                                proximity_attack_held = False
                        if search_forward_held and search_forward_key:
                            if run_input_action(
                                now,
                                "respawn_release_search_forward",
                                lambda: controller.key_up(search_forward_key),
                            ):
                                search_forward_held = False
                                search_move_started_ts = 0.0
                        if (
                            state == "RESPAWN"
                            and auto_respawn_match is not None
                            and not auto_respawn_clicked_this_appearance
                            and auto_respawn_visible_since_ts > 0.0
                            and now - auto_respawn_visible_since_ts >= auto_respawn_click_delay_s
                        ):
                            rx_local = int(auto_respawn_match.top_left[0] + auto_respawn_match.width * 0.5)
                            ry_local = int(auto_respawn_match.top_left[1] + auto_respawn_match.height * 0.5)
                            rx_local += auto_respawn_click_offset_x_px
                            ry_local += auto_respawn_click_offset_y_px
                            rx_local = max(0, min(region["width"] - 1, rx_local))
                            ry_local = max(0, min(region["height"] - 1, ry_local))
                            rx_abs = region["left"] + rx_local
                            ry_abs = region["top"] + ry_local
                            if run_input_action(
                                now,
                                "auto_respawn_click",
                                lambda: click_at_abs(
                                    abs_x=rx_abs,
                                    abs_y=ry_abs,
                                    button=auto_respawn_click_button,
                                    hold_s=auto_respawn_click_hold_s,
                                    move_settle_s=click_move_settle_s,
                                ),
                            ):
                                auto_respawn_clicked_this_appearance = True
                                auto_respawn_wait_hide_after_click = True
                                add_click_marker(rx_local, ry_local, "respawn_click", now)
                                print(
                                    "[RESPAWN] click "
                                    f"{auto_respawn_click_button} ({rx_abs},{ry_abs}) "
                                    f"delay={auto_respawn_click_delay_s:.2f}s"
                                )
                    else:
                        recent_target_lost_ready = bool(
                            now - last_seen_target >= player_anchor_after_target_lost_s
                        )
                        anchor_return_due = bool(
                            player_anchor_enabled
                            and player_anchor_return_on_no_target
                            and state == "SEARCH"
                            and (best_match is None)
                            and (locked_target_name is None)
                            and proximity_nearby_match_count <= 0
                            and recent_target_lost_ready
                            and (now - last_seen_target) >= player_anchor_return_no_target_s
                            and (now - player_anchor_last_return_click_ts) >= player_anchor_return_click_cooldown_s
                        )
                        anchor_scan_click_due = bool(
                            player_anchor_enabled
                            and state == "SEARCH"
                            and anchor_scan_ready
                            and recent_target_lost_ready
                            and proximity_nearby_match_count <= 0
                        )
                        anchor_hunt_click_due = bool(
                            player_anchor_enabled
                            and player_anchor_hunt_enabled
                            and state == "SEARCH"
                            and (best_match is None)
                            and (locked_target_name is None)
                            and proximity_nearby_match_count <= 0
                            and recent_target_lost_ready
                            and (not target_search_frozen)
                            and player_anchor_match is not None
                        )
                        if (
                            player_anchor_enabled
                            and not target_search_frozen
                            and (anchor_scan_click_due or anchor_return_due or anchor_hunt_click_due)
                            and player_anchor_match is not None
                        ):
                            anchor_x_local = int(
                                player_anchor_match.top_left[0] + player_anchor_match.width * 0.5
                            ) + player_anchor_click_offset_x_px
                            anchor_y_local = int(
                                player_anchor_match.top_left[1] + player_anchor_match.height
                                + player_anchor_click_below_px
                            ) + player_anchor_click_offset_y_px
                            anchor_x_local = max(0, min(region["width"] - 1, anchor_x_local))
                            anchor_y_local = max(0, min(region["height"] - 1, anchor_y_local))
                            anchor_abs_x = region["left"] + anchor_x_local
                            anchor_abs_y = region["top"] + anchor_y_local
                            anchor_click_ok = run_input_action(
                                now,
                                "player_anchor_click",
                                lambda: click_at_abs(
                                    abs_x=anchor_abs_x,
                                    abs_y=anchor_abs_y,
                                    button=player_anchor_click_button,
                                    hold_s=player_anchor_click_hold_s,
                                    move_settle_s=player_anchor_move_settle_s,
                                ),
                            )
                            if anchor_click_ok:
                                reason = "scan"
                                if anchor_return_due:
                                    reason = "no_target"
                                    player_anchor_last_return_click_ts = now
                                    if player_anchor_return_pause_s > 0:
                                        target_search_freeze_until_ts = max(
                                            target_search_freeze_until_ts,
                                            now + player_anchor_return_pause_s,
                                        )
                                        player_anchor_resume_pause_until_ts = max(
                                            player_anchor_resume_pause_until_ts,
                                            now + player_anchor_return_pause_s,
                                        )
                                elif anchor_hunt_click_due:
                                    reason = "hunt"
                                    player_anchor_last_return_click_ts = now
                                else:
                                    player_anchor_scan_armed = False
                                    player_anchor_priority_active = False
                                    player_anchor_scan_started_ts = 0.0
                                    player_anchor_retry_ready_ts = 0.0
                                    player_anchor_lost_since_ts = 0.0
                                add_click_marker(anchor_x_local, anchor_y_local, "anchor_click", now)
                                print(
                                    "[ANCHOR] click "
                                    f"{player_anchor_click_button} ({anchor_abs_x},{anchor_abs_y}) "
                                    f"score={player_anchor_match.score:.3f} "
                                    f"reason={reason}"
                                )

                    if state == "ENGAGE":
                        anti_stuck_still_since_ts = 0.0
                        anti_stuck_prev_small = None
                        anti_stuck_last_check_ts = 0.0
                        if anti_stuck_prev_flag:
                            anti_stuck_prev_flag = False
                            print("[ANTI_STUCK] frame_stuck=no")
                        should_hold_proximity_in_engage = bool(
                            proximity_zone_active
                            and not target_search_frozen
                        )
                        proximity_orbit_active_engage = bool(
                            should_hold_proximity_in_engage
                            and proximity_orbit_enabled
                        )
                        if (
                            should_hold_proximity_in_engage
                            and not proximity_attack_held
                            and proximity_hold_key
                        ):
                            if run_input_action(
                                now,
                                "proximity_attack_hold_start_engage",
                                lambda: controller.key_down(proximity_hold_key),
                            ):
                                proximity_attack_held = True
                                print(
                                    f"[INPUT] proximity hold {proximity_hold_key} down "
                                    f"matches={proximity_nearby_match_count} state=ENGAGE"
                                )
                        elif (
                            proximity_attack_held
                            and ((not should_hold_proximity_in_engage) or (not proximity_hold_key))
                        ):
                            if run_input_action(
                                now,
                                "proximity_attack_hold_stop_engage",
                                lambda: controller.key_up(proximity_hold_key),
                            ):
                                proximity_attack_held = False
                                print(f"[INPUT] proximity hold {proximity_hold_key} up state=ENGAGE")
                        if proximity_orbit_active_engage and proximity_attack_held:
                            run_proximity_orbit_step(now, "ENGAGE")
                        if search_forward_held:
                            if run_input_action(now, "search_forward_release_engage", lambda: controller.key_up(search_forward_key)):
                                search_forward_held = False
                                search_move_started_ts = 0.0
                        force_click_on_lock = bool(
                            lock_just_acquired and (click_on_lock_acquire or proximity_zone_active)
                        )
                        meets_stability = (
                            click_min_stable_frames <= 0
                            or best_center_stable_frames >= click_min_stable_frames
                        )
                        if (
                            best_match is not None
                            and click_button
                            and meets_stability
                            and ((not proximity_zone_active) or force_click_on_lock)
                            and (force_click_on_lock or now - last_target_click >= click_target_interval_s)
                        ):
                            target_cx_local = int(best_match.top_left[0] + best_match.width * 0.5) + click_target_offset_x_px
                            # Click below the detected label box, not in its center.
                            target_cy_local = int(best_match.top_left[1] + best_match.height) + click_target_offset_y_px
                            base_center_dx = target_cx_local - (region["width"] * 0.5)
                            base_center_dy = target_cy_local - (region["height"] * 0.5)
                            base_center_distance = math.hypot(base_center_dx, base_center_dy)
                            prediction_allowed = (
                                click_prediction_enabled
                                and lock_target_enabled
                                and locked_target_name is not None
                                and base_center_distance <= click_prediction_center_limit_px
                            )
                            if prediction_allowed:
                                vx, vy = locked_target_velocity_local
                                pred_dx = vx * click_prediction_lead_s
                                pred_dy = vy * click_prediction_lead_s
                                pred_distance = math.hypot(pred_dx, pred_dy)
                                if pred_distance > click_prediction_max_px > 0:
                                    scale = click_prediction_max_px / pred_distance
                                    pred_dx *= scale
                                    pred_dy *= scale
                                target_cx_local += int(round(pred_dx))
                                target_cy_local += int(round(pred_dy))
                            target_cx_local = max(0, min(region["width"] - 1, target_cx_local))
                            target_cy_local = max(0, min(region["height"] - 1, target_cy_local))
                            target_abs_x = region["left"] + target_cx_local
                            target_abs_y = region["top"] + target_cy_local
                            center_dx = target_cx_local - (region["width"] * 0.5)
                            center_dy = target_cy_local - (region["height"] * 0.5)
                            target_distance = math.hypot(center_dx, center_dy)
                            should_click_target = (
                                target_distance > center_tolerance_px
                                if click_only_when_off_center
                                else True
                            )
                            if should_click_target:
                                if run_input_action(
                                    now,
                                    "target_click",
                                    lambda: click_at_abs(
                                        abs_x=target_abs_x,
                                        abs_y=target_abs_y,
                                        button=click_button,
                                        hold_s=click_hold_s,
                                        move_settle_s=click_move_settle_s,
                                    ),
                                ):
                                    last_target_click = now
                                    if target_switch_min_hold_s > 0:
                                        target_switch_block_until_ts = max(
                                            target_switch_block_until_ts,
                                            now + target_switch_min_hold_s,
                                        )
                                    lock_just_acquired = False
                                    add_click_marker(target_cx_local, target_cy_local, "target_click", now)
                                    print(
                                        "[INPUT] "
                                        f"click {click_button} ({target_abs_x},{target_abs_y}) -> {best_match.name} "
                                        f"via={controller.click_backend_name}"
                                    )
    
                        if attack_key and now - last_attack >= attack_interval_s:
                            if run_input_action(now, "attack_press", lambda: controller.press(attack_key)):
                                last_attack = now
                                print(f"[INPUT] key {attack_key}")
    
                        if skill_keys and now - last_skill >= skill_interval_s:
                            skill_key = skill_keys[skill_index % len(skill_keys)]

                            def _cast_skill_burst(
                                c=controller,
                                key_name=skill_key,
                                repeat_count=skill_press_count,
                                hold_s=skill_press_hold_s,
                                gap_s=skill_press_gap_s,
                            ) -> None:
                                for repeat_idx in range(repeat_count):
                                    if skill_use_key_down_up:
                                        c.key_down(key_name)
                                        if hold_s > 0:
                                            time.sleep(hold_s)
                                        c.key_up(key_name)
                                    else:
                                        c.press(key_name)
                                    if repeat_idx + 1 < repeat_count and gap_s > 0:
                                        time.sleep(gap_s)

                            if run_input_action(now, "skill_press", _cast_skill_burst):
                                last_skill = now
                                skill_index += 1
                                print(
                                    f"[INPUT] skill {skill_key} "
                                    f"x{skill_press_count} mode={'hold' if skill_use_key_down_up else 'press'}"
                                )

                        if item_pick_with_key_z and now - last_z_press >= item_pick_key_z_interval_s:
                            def _spam_z_engage(c=controller, h=item_pick_hold_s) -> None:
                                c.key_down("z")
                                if h > 0:
                                    time.sleep(h)
                                c.key_up("z")
                            if run_input_action(now, "z_spam", _spam_z_engage):
                                last_z_press = now

                        anchor_keep_visible_track_active = bool(
                            player_anchor_enabled
                            and player_anchor_keep_visible_enabled
                            and player_anchor_keep_visible_track_enabled
                            and (player_anchor_match is not None)
                            and (not target_search_frozen)
                        )
                        if (
                            anchor_keep_visible_track_active
                            and now - last_anchor_keep_visible_track_ts
                            >= player_anchor_keep_visible_track_interval_s
                        ):
                            anchor_cx_local = int(
                                player_anchor_match.top_left[0] + player_anchor_match.width * 0.5
                            )
                            anchor_cy_local = int(
                                player_anchor_match.top_left[1] + player_anchor_match.height * 0.5
                            )
                            target_x_local = float(region["width"]) * player_anchor_keep_visible_target_x_ratio
                            target_y_local = float(region["height"]) * player_anchor_keep_visible_target_y_ratio
                            err_x = float(anchor_cx_local) - target_x_local
                            err_y = float(anchor_cy_local) - target_y_local
                            rotate_dx = 0
                            rotate_dy = 0
                            if abs(err_x) > player_anchor_keep_visible_deadzone_x_px:
                                rotate_dx = int(round(err_x * player_anchor_keep_visible_track_gain_x))
                                if rotate_dx == 0:
                                    rotate_dx = 1 if err_x > 0 else -1
                            if abs(err_y) > player_anchor_keep_visible_deadzone_y_px:
                                rotate_dy = int(round(err_y * player_anchor_keep_visible_track_gain_y))
                                if rotate_dy == 0:
                                    rotate_dy = 1 if err_y > 0 else -1
                            rotate_dx = max(
                                -player_anchor_keep_visible_track_max_dx_px,
                                min(player_anchor_keep_visible_track_max_dx_px, rotate_dx),
                            )
                            rotate_dy = max(
                                -player_anchor_keep_visible_track_max_dy_px,
                                min(player_anchor_keep_visible_track_max_dy_px, rotate_dy),
                            )
                            if player_anchor_keep_visible_track_invert_x:
                                rotate_dx *= -1
                            if player_anchor_keep_visible_track_invert_y:
                                rotate_dy *= -1
                            if run_camera_drag(
                                now,
                                "anchor_keep_visible_track_engage",
                                rotate_dx,
                                rotate_dy,
                                hold_s=player_anchor_keep_visible_track_hold_s,
                                button=search_rotate_button,
                            ):
                                last_anchor_keep_visible_track_ts = now
                                print(
                                    "[ANCHOR] keep_visible_track "
                                    f"err=({err_x:.0f},{err_y:.0f}) "
                                    f"dx={rotate_dx} dy={rotate_dy}"
                                )
                        if (
                            player_anchor_keep_visible_enabled
                            and anchor_keep_visible_track_active != anchor_keep_visible_track_prev_active
                        ):
                            anchor_keep_visible_track_prev_active = anchor_keep_visible_track_active
                            print(
                                "[ANCHOR] keep_visible_track="
                                f"{'on' if anchor_keep_visible_track_active else 'off'}"
                            )

                        anchor_keep_visible_active = bool(
                            player_anchor_enabled
                            and player_anchor_keep_visible_enabled
                            and (player_anchor_match is None)
                            and player_anchor_priority_active
                            and player_anchor_lost_since_ts > 0.0
                            and (
                                now - player_anchor_lost_since_ts
                                >= player_anchor_keep_visible_missing_after_s
                            )
                            and (not target_search_frozen)
                        )
                        if (
                            player_anchor_enabled
                            and player_anchor_keep_visible_enabled
                            and anchor_keep_visible_active != anchor_keep_visible_prev_active
                        ):
                            anchor_keep_visible_prev_active = anchor_keep_visible_active
                            print(
                                "[ANCHOR] keep_visible_scan="
                                f"{'on' if anchor_keep_visible_active else 'off'}"
                            )
                        if (
                            anchor_keep_visible_active
                            and now - last_anchor_keep_visible_rotate_ts
                            >= player_anchor_keep_visible_rotate_interval_s
                        ):
                            rotate_dx = int(
                                player_anchor_keep_visible_rotate_dx_px
                                * anchor_keep_visible_horizontal_dir
                            )
                            rotate_dy = int(
                                player_anchor_keep_visible_rotate_dy_px
                                * anchor_keep_visible_vertical_dir
                            )
                            if run_camera_drag(
                                now,
                                "anchor_keep_visible_rotate_engage",
                                rotate_dx,
                                rotate_dy,
                                hold_s=player_anchor_keep_visible_rotate_hold_s,
                                button=search_rotate_button,
                            ):
                                last_anchor_keep_visible_rotate_ts = now
                                anchor_keep_visible_horizontal_dir *= -1
                                if player_anchor_keep_visible_rotate_dy_px > 0:
                                    anchor_keep_visible_vertical_step_idx += 1
                                    if (
                                        anchor_keep_visible_vertical_step_idx
                                        >= player_anchor_keep_visible_vertical_flip_every
                                    ):
                                        anchor_keep_visible_vertical_step_idx = 0
                                        anchor_keep_visible_vertical_dir *= -1
                                print(
                                    "[ANCHOR] keep_visible_rotate "
                                    f"dx={rotate_dx} dy={rotate_dy}"
                                )

                    elif state == "SEARCH":
                        if anchor_keep_visible_prev_active:
                            anchor_keep_visible_prev_active = False
                            print("[ANCHOR] keep_visible_scan=off")
                        if anchor_keep_visible_track_prev_active:
                            anchor_keep_visible_track_prev_active = False
                            print("[ANCHOR] keep_visible_track=off")
                        if (
                            item_pick_enabled
                            and best_item_match is not None
                            and not item_clicked_this_appearance
                            and item_first_detected_ts > 0.0
                            and now - item_first_detected_ts >= item_pick_detect_delay_s
                        ):
                            item_cx_local = int(best_item_match.top_left[0] + best_item_match.width * 0.5) + item_pick_offset_x_px
                            item_cy_local = int(best_item_match.top_left[1] + best_item_match.height * 0.5) + item_pick_offset_y_px
                            item_cx_local = max(0, min(region["width"] - 1, item_cx_local))
                            item_cy_local = max(0, min(region["height"] - 1, item_cy_local))
                            item_abs_x = region["left"] + item_cx_local
                            item_abs_y = region["top"] + item_cy_local
                            if item_pick_with_key_z:
                                def _press_z_with_hold(c=controller, h=item_pick_hold_s) -> None:
                                    c.key_down("z")
                                    if h > 0:
                                        time.sleep(h)
                                    c.key_up("z")
                                item_pick_action_ok = run_input_action(
                                    now,
                                    "item_pick_key_z",
                                    _press_z_with_hold,
                                )
                            else:
                                item_pick_action_ok = run_input_action(
                                    now,
                                    "item_pick_click",
                                    lambda: click_at_abs(
                                        abs_x=item_abs_x,
                                        abs_y=item_abs_y,
                                        button=item_pick_button,
                                        hold_s=item_pick_hold_s,
                                        move_settle_s=item_pick_move_settle_s,
                                    ),
                                )
                            if item_pick_action_ok:
                                last_item_pick = now
                                item_clicked_this_appearance = True
                                add_click_marker(item_cx_local, item_cy_local, "item_click", now)
                                if item_pick_with_key_z:
                                    print(
                                        "[ITEM] "
                                        f"pick key=z -> {best_item_match.name} "
                                        f"delay={item_pick_detect_delay_s:.2f}s via={controller.backend_name}"
                                    )
                                else:
                                    print(
                                        "[ITEM] "
                                        f"pick {item_pick_button} ({item_abs_x},{item_abs_y}) -> {best_item_match.name} "
                                        f"delay={item_pick_detect_delay_s:.2f}s via={controller.click_backend_name}"
                                    )
    
                        if item_pick_with_key_z and now - last_z_press >= item_pick_key_z_interval_s:
                            def _spam_z_search(c=controller, h=item_pick_hold_s) -> None:
                                c.key_down("z")
                                if h > 0:
                                    time.sleep(h)
                                c.key_up("z")
                            if run_input_action(now, "z_spam", _spam_z_search):
                                last_z_press = now

                        items_pending = bool(item_pick_enabled and best_item_match is not None)
                        recent_target_lost_ready = bool(
                            now - last_seen_target >= player_anchor_after_target_lost_s
                        )
                        anchor_hunt_mode = bool(
                            player_anchor_enabled
                            and player_anchor_hunt_enabled
                            and (locked_target_name is None)
                            and (best_match is None)
                            and proximity_nearby_match_count <= 0
                            and recent_target_lost_ready
                            and (not target_search_frozen)
                            and (not near_player_priority_waiting)
                        )
                        anchor_hunt_scan_active = bool(
                            anchor_hunt_mode
                            and (player_anchor_match is None)
                            and (not items_pending)
                        )
                        anchor_return_waiting = bool(
                            player_anchor_enabled
                            and player_anchor_return_on_no_target
                            and (locked_target_name is None)
                            and (best_match is None)
                            and proximity_nearby_match_count <= 0
                            and recent_target_lost_ready
                            and (now - last_seen_target) >= player_anchor_return_no_target_s
                            and (not near_player_priority_waiting)
                        )
                        can_patrol = (
                            ((not lock_target_enabled) or (locked_target_name is None))
                            and not items_pending
                            and not anchor_return_waiting
                            and not anchor_hunt_mode
                            and not near_player_priority_waiting
                        )
                        anchor_scan_active = bool(
                            anchor_scan_ready
                            and recent_target_lost_ready
                            and (not target_search_frozen)
                            and (player_anchor_match is None)
                        )
                        if anchor_scan_active:
                            if player_anchor_scan_started_ts <= 0.0:
                                player_anchor_scan_started_ts = now
                            elif now - player_anchor_scan_started_ts >= player_anchor_scan_max_duration_s:
                                player_anchor_scan_armed = False
                                player_anchor_priority_active = False
                                player_anchor_scan_started_ts = 0.0
                                player_anchor_lost_since_ts = 0.0
                                player_anchor_retry_ready_ts = now + max(0.5, player_anchor_scan_delay_s)
                                player_anchor_resume_pause_until_ts = now + player_anchor_resume_pause_s
                                if search_forward_held and search_forward_key:
                                    if run_input_action(
                                        now,
                                        "anchor_scan_timeout_release_forward",
                                        lambda: controller.key_up(search_forward_key),
                                    ):
                                        search_forward_held = False
                                        search_move_started_ts = 0.0
                                anchor_scan_active = False
                                print(
                                    "[ANCHOR] scan_timeout "
                                    f"resume_farm=on pause={player_anchor_resume_pause_s:.1f}s "
                                    f"retry_in={max(0.5, player_anchor_scan_delay_s):.1f}s"
                                )
                        else:
                            player_anchor_scan_started_ts = 0.0
                        scan_patrol_allowed = bool(
                            can_patrol
                            or anchor_scan_active
                            or anchor_return_waiting
                            or anchor_hunt_scan_active
                        )
                        if near_player_priority_waiting:
                            scan_patrol_allowed = False
                        if player_anchor_enabled and anchor_scan_active != player_anchor_scan_prev:
                            player_anchor_scan_prev = anchor_scan_active
                            print(f"[ANCHOR] scan={'on' if anchor_scan_active else 'off'}")
                        if player_anchor_enabled and anchor_hunt_scan_active != anchor_hunt_prev:
                            anchor_hunt_prev = anchor_hunt_scan_active
                            if anchor_hunt_scan_active:
                                anchor_hunt_phase_idx = 0
                                anchor_hunt_phase_progress_px = 0.0
                                anchor_hunt_pending_pitch_dy_px = 0
                            print(f"[ANCHOR] hunt={'on' if anchor_hunt_scan_active else 'off'}")
                        scan_mode = bool(search_scan_started)
                        if anchor_scan_active or anchor_return_waiting or anchor_hunt_scan_active:
                            scan_mode = True
                        frame_motion_stuck_now = False
                        proximity_target_in_zone = bool(
                            proximity_zone_active
                            and not target_search_frozen
                        )
                        proximity_control_allowed = bool(
                            can_patrol
                            or (locked_target_name is not None)
                            or anchor_lost_active
                        )
                        proximity_orbit_active = bool(
                            proximity_target_in_zone
                            and proximity_orbit_enabled
                            and proximity_control_allowed
                        )
                        should_hold_forward = bool(
                            search_forward_key
                            and can_patrol
                            and search_forward_continuous
                            and now >= player_anchor_resume_pause_until_ts
                            and not scan_mode
                            and not anchor_scan_active
                            and not proximity_orbit_active
                        )
                        if should_hold_forward and not search_forward_held:
                            if run_input_action(now, "search_forward_hold_start", lambda: controller.key_down(search_forward_key)):
                                search_forward_held = True
                                search_move_started_ts = now
                                print(f"[INPUT] search hold {search_forward_key} down")
                        elif search_forward_held and not should_hold_forward:
                            if run_input_action(now, "search_forward_hold_stop", lambda: controller.key_up(search_forward_key)):
                                search_forward_held = False
                                search_move_started_ts = 0.0
                                print(f"[INPUT] search hold {search_forward_key} up")

                        _eff_zoom_interval = fast_scan_zoom_interval_s if fast_scan_active else search_zoom_interval_s
                        zoom_step_limit_reached = bool(
                            search_zoom_max_steps_per_search > 0
                            and search_zoom_steps_in_state >= search_zoom_max_steps_per_search
                        )
                        if (
                            can_patrol
                            and search_zoom_out_enabled
                            and search_elapsed >= search_zoom_start_after_s
                            and not zoom_step_limit_reached
                            and now - last_search_zoom >= _eff_zoom_interval
                        ):
                            if run_input_action(now, "search_zoom_out", lambda: controller.scroll(search_zoom_step)):
                                last_search_zoom = now
                                search_zoom_steps_in_state += 1
                                search_zoom_limit_logged = False
                                print(
                                    "[INPUT] search zoom "
                                    f"step={search_zoom_step} "
                                    f"count={search_zoom_steps_in_state}"
                                )
                        elif zoom_step_limit_reached and (not search_zoom_limit_logged):
                            search_zoom_limit_logged = True
                            print(
                                "[SEARCH] zoom_limit_reached "
                                f"steps={search_zoom_steps_in_state}"
                            )
    
                        anchor_rotate_enabled = bool(
                            search_rotate_enabled or anchor_scan_active or anchor_hunt_scan_active
                        )
                        rotate_fast_mode = bool(fast_scan_active or anchor_scan_active)
                        _eff_rotate_interval = fast_scan_interval_s if rotate_fast_mode else search_rotate_interval_s
                        _eff_rotate_dx = int(search_rotate_dx_px * (fast_scan_dx_multiplier if rotate_fast_mode else 1.0))
                        _eff_rotate_dy = int(search_rotate_dy_px)
                        _eff_rotate_hold_s = search_rotate_hold_s
                        if anchor_scan_active:
                            _eff_rotate_interval = min(
                                _eff_rotate_interval,
                                player_anchor_scan_rotate_interval_s,
                            )
                            if player_anchor_scan_rotate_dx_px > 0:
                                rotate_sign = -1 if search_rotate_dx_px < 0 else 1
                                _eff_rotate_dx = int(player_anchor_scan_rotate_dx_px * rotate_sign)
                            _eff_rotate_dy = int(player_anchor_scan_rotate_dy_px)
                            if _eff_rotate_dx == 0 and _eff_rotate_dy == 0:
                                _eff_rotate_dx = 85
                            _eff_rotate_hold_s = max(
                                _eff_rotate_hold_s,
                                player_anchor_scan_rotate_hold_s,
                            )
                        if anchor_hunt_scan_active:
                            _eff_rotate_interval = max(
                                0.03,
                                player_anchor_hunt_interval_s,
                            )
                            _eff_rotate_dx = int(player_anchor_hunt_dx_px)
                            _eff_rotate_dy = int(player_anchor_hunt_dy_px)
                            _eff_rotate_hold_s = max(
                                _eff_rotate_hold_s,
                                player_anchor_hunt_hold_s,
                            )
                        if anchor_scan_active and _eff_rotate_dx == 0 and _eff_rotate_dy == 0:
                            _eff_rotate_dx = 85
                        if (
                            scan_mode
                            and search_scan_full_turn_effective
                            and (not anchor_scan_active)
                            and (not anchor_hunt_scan_active)
                        ):
                            _eff_rotate_interval = max(
                                0.03,
                                _eff_rotate_interval / search_scan_speed_multiplier,
                            )
                            _eff_rotate_dx = int(_eff_rotate_dx * search_scan_speed_multiplier)
                        _eff_rotate_dx = max(
                            -search_rotate_max_action_px,
                            min(search_rotate_max_action_px, _eff_rotate_dx),
                        )
                        if (
                            scan_patrol_allowed
                            and scan_mode
                            and anchor_rotate_enabled
                            and now - last_search_rotate >= _eff_rotate_interval
                        ):
                            vertical_sweep_active = False
                            anchor_hunt_pitch_action = False
                            if anchor_hunt_scan_active:
                                if anchor_hunt_pending_pitch_dy_px != 0:
                                    rotate_dx = 0
                                    rotate_dy = int(anchor_hunt_pending_pitch_dy_px)
                                    anchor_hunt_pitch_action = True
                                else:
                                    hunt_sign = -1 if search_rotate_dx_px < 0 else 1
                                    rotate_dx = int(max(1, abs(_eff_rotate_dx)) * hunt_sign)
                                    rotate_dy = 0
                            else:
                                rotate_dx = int(_eff_rotate_dx * search_rotate_dir)
                                vertical_sweep_active = bool(
                                    search_rotate_vertical_enabled
                                    and search_rotate_vertical_dy_px != 0
                                    and (not anchor_scan_active)
                                    and (best_match is None)
                                    and (player_anchor_match is None)
                                    and proximity_nearby_match_count <= 0
                                    and search_elapsed >= search_rotate_vertical_after_s
                                )
                                rotate_dy = int(_eff_rotate_dy)
                                if vertical_sweep_active:
                                    if search_rotate_vertical_up_only:
                                        rotate_dy += int(search_rotate_vertical_dy_px)
                                    else:
                                        rotate_dy += int(search_rotate_vertical_dy_px * search_rotate_vertical_dir)
                            rotate_dy = max(
                                -search_rotate_max_action_px,
                                min(search_rotate_max_action_px, rotate_dy),
                            )
                            cam_abs_x = region["left"] + (region["width"] // 2)
                            cam_abs_y = region["top"] + (region["height"] // 2)
                            max_step_axis = max(abs(rotate_dx), abs(rotate_dy))
                            rotate_steps = max(
                                search_rotate_smooth_steps,
                                int(math.ceil(max_step_axis / max(1, search_rotate_max_step_px))),
                            )

                            def _rotate_camera() -> None:
                                if controller.click_backend_name != "arduino":
                                    controller.move_to(cam_abs_x, cam_abs_y)
                                controller.mouse_down(search_rotate_button)
                                try:
                                    time.sleep(0.01)
                                    # Split one large camera drag into smaller relative steps
                                    # to avoid jumpy rotation and make target reacquire smoother.
                                    prev_x = 0
                                    prev_y = 0
                                    for step_idx in range(1, rotate_steps + 1):
                                        target_x = int(round((rotate_dx * step_idx) / rotate_steps))
                                        target_y = int(round((rotate_dy * step_idx) / rotate_steps))
                                        step_dx = target_x - prev_x
                                        step_dy = target_y - prev_y
                                        prev_x = target_x
                                        prev_y = target_y
                                        if step_dx != 0 or step_dy != 0:
                                            controller.move_rel(step_dx, step_dy)
                                        if (
                                            search_rotate_smooth_step_delay_s > 0
                                            and step_idx < rotate_steps
                                        ):
                                            time.sleep(search_rotate_smooth_step_delay_s)
                                    if _eff_rotate_hold_s > 0:
                                        time.sleep(_eff_rotate_hold_s)
                                finally:
                                    controller.mouse_up(search_rotate_button)
                                    if controller.click_backend_name != "arduino":
                                        controller.move_to(cam_abs_x, cam_abs_y)
    
                            if run_input_action(now, "search_rotate_camera", _rotate_camera):
                                last_search_rotate = now
                                if anchor_hunt_scan_active:
                                    if anchor_hunt_pitch_action:
                                        anchor_hunt_pending_pitch_dy_px = 0
                                    else:
                                        anchor_hunt_phase_progress_px += float(abs(rotate_dx))
                                        if anchor_hunt_phase_progress_px >= player_anchor_hunt_full_rotation_px:
                                            prev_phase_idx = anchor_hunt_phase_idx
                                            anchor_hunt_phase_progress_px = 0.0
                                            anchor_hunt_phase_idx = (anchor_hunt_phase_idx + 1) % 3
                                            if prev_phase_idx == 0 and anchor_hunt_phase_idx == 1:
                                                anchor_hunt_pending_pitch_dy_px = int(
                                                    player_anchor_hunt_pitch_up_dy_px
                                                )
                                            elif prev_phase_idx == 1 and anchor_hunt_phase_idx == 2:
                                                anchor_hunt_pending_pitch_dy_px = int(
                                                    -2 * player_anchor_hunt_pitch_up_dy_px
                                                )
                                            else:
                                                anchor_hunt_pending_pitch_dy_px = int(
                                                    player_anchor_hunt_pitch_up_dy_px
                                                )
                                            if anchor_hunt_pending_pitch_dy_px != 0:
                                                print(
                                                    "[ANCHOR] hunt_phase "
                                                    f"{prev_phase_idx}->{anchor_hunt_phase_idx} "
                                                    f"pitch_dy={anchor_hunt_pending_pitch_dy_px}"
                                                )
                                elif search_rotate_alternate:
                                    search_rotate_dir *= -1
                                if vertical_sweep_active and (not search_rotate_vertical_up_only):
                                    search_rotate_vertical_step_idx += 1
                                    if search_rotate_vertical_step_idx >= search_rotate_vertical_flip_every:
                                        search_rotate_vertical_step_idx = 0
                                        search_rotate_vertical_dir *= -1
                                if search_scan_full_turn_effective:
                                    search_scan_progress_px += float(max(abs(rotate_dx), abs(rotate_dy)))
                                    if search_scan_started and search_scan_progress_px >= search_scan_full_rotation_px:
                                        print(
                                            "[SEARCH] full_rotation_done "
                                            f"progress={search_scan_progress_px:.0f}/{search_scan_full_rotation_px:.0f}px"
                                        )
                                print(
                                    f"[INPUT] search rotate button={search_rotate_button} "
                                    f"dx={rotate_dx} dy={rotate_dy} steps={rotate_steps}"
                                )
    
                        if (
                            can_patrol
                            and search_forward_key
                            and not search_forward_continuous
                            and now >= player_anchor_resume_pause_until_ts
                            and not scan_mode
                            and not proximity_orbit_active
                            and now - last_search_move >= search_forward_interval_s
                        ):
                            if run_input_action(
                                now,
                                "search_move_key_down",
                                lambda: controller.key_down(search_forward_key),
                            ):
                                if search_forward_hold_s > 0:
                                    time.sleep(search_forward_hold_s)
                                run_input_action(
                                    now,
                                    "search_move_key_up",
                                    lambda: controller.key_up(search_forward_key),
                                )
                                last_search_move = now
                                last_search_move_attempt_ts = now
                                print(
                                    f"[INPUT] search move {search_forward_key} "
                                    f"hold={search_forward_hold_s:.2f}s phase={'scan' if scan_mode else 'forward'}"
                                )

                        movement_for_proximity = bool(search_forward_held)
                        if not search_forward_continuous and last_search_move_attempt_ts > 0.0:
                            pulse_window_s = max(0.08, search_forward_hold_s + 0.08)
                            if now - last_search_move_attempt_ts <= pulse_window_s:
                                movement_for_proximity = True
                        if proximity_orbit_active:
                            movement_for_proximity = True
                        should_hold_proximity_attack = bool(
                            proximity_target_in_zone
                            and proximity_control_allowed
                            and (movement_for_proximity or (not proximity_only_with_movement))
                        )
                        if should_hold_proximity_attack and not proximity_attack_held and proximity_hold_key:
                            if run_input_action(
                                now,
                                "proximity_attack_hold_start",
                                lambda: controller.key_down(proximity_hold_key),
                            ):
                                proximity_attack_held = True
                                print(
                                    f"[INPUT] proximity hold {proximity_hold_key} down "
                                    f"matches={proximity_nearby_match_count}"
                                )
                        elif proximity_attack_held and (
                            (not should_hold_proximity_attack) or (not proximity_hold_key)
                        ):
                            if run_input_action(
                                now,
                                "proximity_attack_hold_stop",
                                lambda: controller.key_up(proximity_hold_key),
                            ):
                                proximity_attack_held = False
                                print(f"[INPUT] proximity hold {proximity_hold_key} up")
                        if proximity_orbit_active and should_hold_proximity_attack:
                            run_proximity_orbit_step(now, "SEARCH")

                        if anti_stuck_enabled and can_patrol and not target_search_frozen:
                            movement_active = False
                            move_elapsed_s = 0.0
                            if search_forward_continuous:
                                movement_active = bool(search_forward_held)
                                if search_move_started_ts > 0.0:
                                    move_elapsed_s = now - search_move_started_ts
                            else:
                                recent_window_s = max(
                                    anti_stuck_check_interval_s * 2.0,
                                    search_forward_hold_s + 0.25,
                                )
                                if (
                                    last_search_move_attempt_ts > 0.0
                                    and now - last_search_move_attempt_ts <= recent_window_s
                                ):
                                    movement_active = True
                                    move_elapsed_s = now - last_search_move_attempt_ts
                            if movement_active and move_elapsed_s >= anti_stuck_arm_after_move_s and not scan_mode:
                                if now - anti_stuck_last_check_ts >= anti_stuck_check_interval_s:
                                    motion_gray = frame_gray
                                    if 0 < ignore_top_px < motion_gray.shape[0] - 2:
                                        motion_gray = motion_gray[ignore_top_px:, :]
                                    small_w = 128
                                    base_w = max(1, motion_gray.shape[1])
                                    base_h = max(1, motion_gray.shape[0])
                                    small_h = max(32, int(base_h * (small_w / base_w)))
                                    small = cv2.resize(
                                        motion_gray,
                                        (small_w, small_h),
                                        interpolation=cv2.INTER_AREA,
                                    )
                                    small = cv2.GaussianBlur(small, (5, 5), 0)
                                    if anti_stuck_prev_small is not None:
                                        mean_diff = float(
                                            np.mean(cv2.absdiff(small, anti_stuck_prev_small))
                                        )
                                        if mean_diff < anti_stuck_diff_threshold:
                                            if anti_stuck_still_since_ts <= 0.0:
                                                anti_stuck_still_since_ts = now
                                        else:
                                            anti_stuck_still_since_ts = 0.0
                                    anti_stuck_prev_small = small
                                    anti_stuck_last_check_ts = now
                                frame_motion_stuck_now = bool(
                                    anti_stuck_still_since_ts > 0.0
                                    and now - anti_stuck_still_since_ts >= anti_stuck_timeout_s
                                )
                            else:
                                anti_stuck_still_since_ts = 0.0
                                anti_stuck_prev_small = None
                                anti_stuck_last_check_ts = 0.0
                        else:
                            anti_stuck_still_since_ts = 0.0
                            anti_stuck_prev_small = None
                            anti_stuck_last_check_ts = 0.0

                        if frame_motion_stuck_now != anti_stuck_prev_flag:
                            anti_stuck_prev_flag = frame_motion_stuck_now
                            print(
                                "[ANTI_STUCK] "
                                f"frame_stuck={'yes' if frame_motion_stuck_now else 'no'}"
                            )

                        no_target_long_enough = bool(
                            now - last_seen_target >= minimap_turnaround_no_target_grace_s
                        )
                        need_recovery_turnaround = bool(
                            minimap_zone_lost or minimap_stuck_now or frame_motion_stuck_now
                        )
                        if (
                            can_patrol
                            and not target_search_frozen
                            and no_target_long_enough
                            and need_recovery_turnaround
                        ):
                            if minimap_zone_lost:
                                turn_reason = "out_of_zone"
                            elif minimap_stuck_now:
                                turn_reason = "stuck"
                            else:
                                turn_reason = "frame_stuck"
                            if do_minimap_turnaround(now, turn_reason):
                                can_patrol = False
                                scan_mode = True

                    if (
                        auto_keys_enabled
                        and auto_key_schedule
                        and state not in {"RESPAWN", "RESPAWN_PAUSE"}
                    ):
                        now = time.perf_counter()
                        for auto_key_name, auto_key_interval_s in auto_key_schedule:
                            due_ts = auto_key_next_due.get(auto_key_name, now)
                            if now < due_ts:
                                continue

                            def _auto_key_burst(
                                c=controller,
                                key_name=auto_key_name,
                                repeat_count=auto_key_press_count,
                                hold_s=auto_key_press_hold_s,
                                gap_s=auto_key_press_gap_s,
                            ) -> None:
                                for repeat_idx in range(repeat_count):
                                    if auto_key_use_key_down_up:
                                        c.key_down(key_name)
                                        if hold_s > 0:
                                            time.sleep(hold_s)
                                        c.key_up(key_name)
                                    else:
                                        c.press(key_name)
                                    if repeat_idx + 1 < repeat_count and gap_s > 0:
                                        time.sleep(gap_s)

                            auto_key_ok = run_input_action(
                                now,
                                f"auto_key_{auto_key_name}",
                                _auto_key_burst,
                            )
                            if auto_key_ok:
                                auto_key_next_due[auto_key_name] = now + auto_key_interval_s
                                print(
                                    f"[INPUT] auto_key {auto_key_name} "
                                    f"x{auto_key_press_count} mode={'hold' if auto_key_use_key_down_up else 'press'} "
                                    f"interval={auto_key_interval_s:.2f}s "
                                    f"next_in={auto_key_interval_s:.1f}s"
                                )
                            else:
                                _retry_s = min(0.5, auto_key_interval_s)
                                auto_key_next_due[auto_key_name] = now + _retry_s
                                print(
                                    f"[WARN] auto_key failed key={auto_key_name} "
                                    f"retry_in={_retry_s:.2f}s"
                                )

                    frame_count += 1
                    if now - last_fps_log >= fps_log_interval_s:
                        elapsed = now - t0
                        fps = frame_count / elapsed if elapsed > 0 else 0.0
                        if auto_keys_enabled and auto_key_schedule:
                            _ak_parts = []
                            for _ak_name, _ak_interval in auto_key_schedule:
                                _ak_due = auto_key_next_due.get(_ak_name, now)
                                _ak_remaining = max(0.0, _ak_due - now)
                                _ak_parts.append(f"{_ak_name}:{_ak_remaining:.1f}s")
                            print(f"[AUTO_KEY] next: {', '.join(_ak_parts)}")
                        if minimap_enabled and minimap_region is not None:
                            mm_state = "zone_lost" if minimap_zone_lost else ("stuck" if minimap_stuck_now else "ok")
                            if proximity_combat_enabled:
                                print(
                                    f"[INFO] STATE={state} FPS~{fps:.1f} MINIMAP={mm_state} "
                                    f"PROX={proximity_nearby_match_count} PROX_HOLD={'on' if proximity_attack_held else 'off'}"
                                )
                            else:
                                print(f"[INFO] STATE={state} FPS~{fps:.1f} MINIMAP={mm_state}")
                        else:
                            if proximity_combat_enabled:
                                print(
                                    f"[INFO] STATE={state} FPS~{fps:.1f} "
                                    f"PROX={proximity_nearby_match_count} PROX_HOLD={'on' if proximity_attack_held else 'off'}"
                                )
                            else:
                                print(f"[INFO] STATE={state} FPS~{fps:.1f}")
                        last_fps_log = now
    
                    if show_preview:
                        if click_marker_ttl_s > 0 and click_markers:
                            click_markers = [
                                marker
                                for marker in click_markers
                                if now - marker[3] <= click_marker_ttl_s
                            ]
                        frame_bgr = draw_preview_frame(
                            frame_bgr,
                            state,
                            display_matches,
                            click_markers=click_markers,
                            now_ts=now,
                            click_marker_ttl_s=click_marker_ttl_s,
                            locked_target_name=locked_target_name or "",
                            player_anchor_detected=bool(player_anchor_match is not None),
                            player_anchor_score=float(player_anchor_match.score) if player_anchor_match is not None else 0.0,
                        )
                        cv2.imshow("bot_preview", frame_bgr)
                        if cv2.waitKey(1) & 0xFF == ord("q"):
                            break
    
                    if target_frame_s > 0:
                        elapsed_loop_s = time.perf_counter() - frame_loop_started_ts
                        remaining_s = target_frame_s - elapsed_loop_s
                        if remaining_s > 0:
                            time.sleep(remaining_s)
                    elif loop_sleep_s > 0:
                        time.sleep(loop_sleep_s)
    finally:
        if controller is not None and proximity_attack_held and proximity_hold_key:
            try:
                controller.key_up(proximity_hold_key)
            except Exception:
                pass
        if controller is not None and search_forward_held and search_forward_key:
            try:
                controller.key_up(search_forward_key)
            except Exception:
                pass

    if show_preview:
        cv2.destroyAllWindows()


def main() -> None:
    _configure_stdio()
    args = parse_args()
    config_path = Path(args.config).resolve()
    config = load_config(config_path)
    config["_config_path"] = str(config_path)

    region_config = config.get("region", {})
    if not isinstance(region_config, dict):
        raise SystemExit("Pole 'region' w configu musi byc obiektem.")
    region = normalize_region(region_config)

    if args.left is not None:
        region["left"] = args.left
    if args.top is not None:
        region["top"] = args.top
    if args.width is not None:
        region["width"] = args.width
    if args.height is not None:
        region["height"] = args.height
    region = normalize_region(region)

    preview_only = bool(args.preview_only)
    show_preview = True if preview_only else (bool(config.get("preview", False)) if args.preview is None else bool(args.preview))

    print(
        "[INFO] start "
        f"region=({region['left']},{region['top']},{region['width']},{region['height']}) "
        f"preview={show_preview} preview_only={preview_only} config={config_path}"
    )
    run_bot(region=region, config=config, show_preview=show_preview, preview_only=preview_only)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[INFO] Zatrzymano (Ctrl+C).")
