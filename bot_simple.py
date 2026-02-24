from __future__ import annotations

import argparse
import math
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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Simple bot (forward/back search + engage on mob)"
    )
    parser.add_argument("--config", type=str, default="bot_config.json")
    parser.add_argument("--left", type=int)
    parser.add_argument("--top", type=int)
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--preview", dest="preview", action="store_true")
    parser.add_argument("--no-preview", dest="preview", action="store_false")
    parser.set_defaults(preview=None)
    parser.add_argument(
        "--preview-only",
        action="store_true",
        default=False,
        help="Show preview without input actions.",
    )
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


def match_center_local(match: MatchResult) -> tuple[int, int]:
    return (
        int(match.top_left[0] + match.width * 0.5),
        int(match.top_left[1] + match.height * 0.5),
    )


def pick_match(
    matches: list[MatchResult],
    region_width: int,
    region_height: int,
    prefer_center: bool,
) -> MatchResult | None:
    if not matches:
        return None
    if not prefer_center:
        return matches[0]
    cx = region_width * 0.5
    cy = region_height * 0.5
    return min(
        matches,
        key=lambda match: (
            math.hypot(match_center_local(match)[0] - cx, match_center_local(match)[1] - cy),
            -match.score,
        ),
    )


def _parse_active_names(raw_active: Any) -> set[str]:
    if not isinstance(raw_active, list):
        return set()
    names: set[str] = set()
    for raw_name in raw_active:
        name = str(raw_name).strip()
        if name:
            names.add(name)
    return names


def _select_simple_targets(config: dict[str, Any], config_dir: Path) -> list[TargetSpec]:
    all_targets = load_targets(config, config_dir)
    if not all_targets:
        return []
    detection = config.get("detection", {})
    active_names = _parse_active_names(
        detection.get("active_targets", []) if isinstance(detection, dict) else []
    )
    mobs = [
        target
        for target in all_targets
        if target.category == "mob" and (not active_names or target.name in active_names)
    ]
    if mobs:
        return mobs
    if active_names:
        fallback = [target for target in all_targets if target.name in active_names]
        if fallback:
            print("[WARN] Brak kategorii 'mob' w aktywnych targetach. Uzywam aktywnych targetow.")
            return fallback
    return [target for target in all_targets if target.category == "mob"]


def _create_controller(config: dict[str, Any]) -> InputController:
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
    return create_input_controller(
        prefer_direct=True,
        failsafe=bool(config.get("failsafe", True)),
        prefer_autoit_click=prefer_autoit_click,
        prefer_pywinauto_click=prefer_pywinauto_click,
        click_backend=click_backend,
        vmulti_dll_path=vmulti_dll_path,
        arduino_port=arduino_port,
        arduino_baudrate=arduino_baudrate,
        arduino_timeout_s=arduino_timeout_s,
        arduino_connect_delay_s=arduino_connect_delay_s,
    )


def run_bot(
    *,
    region: dict[str, int],
    config: dict[str, Any],
    show_preview: bool,
    preview_only: bool,
) -> None:
    detection = config.get("detection", {})
    if not isinstance(detection, dict):
        detection = {}
    combat = config.get("combat", {})
    if not isinstance(combat, dict):
        combat = {}
    navigation = config.get("navigation", {})
    if not isinstance(navigation, dict):
        navigation = {}
    simple = config.get("simple_bot", {})
    if not isinstance(simple, dict):
        simple = {}

    config_path = Path(str(config.get("_config_path", "bot_config.json"))).resolve()
    config_dir = config_path.parent
    targets = _select_simple_targets(config, config_dir)
    if not targets:
        raise SystemExit("Brak targetow dla prostego trybu (kategoria 'mob').")
    templates = load_target_images(targets)
    targets = [target for target in targets if target.name in templates]
    if not targets:
        raise SystemExit("Nie udalo sie zaladowac zadnych templatek dla prostego trybu.")

    prefer_center_target = bool(detection.get("prefer_center_target", False))
    hold_target_timeout_s = max(
        0.1,
        float(
            simple.get(
                "lost_target_timeout_s",
                detection.get("hold_target_timeout_s", 0.5),
            )
        ),
    )
    click_on_detect = bool(simple.get("click_on_detect", True))
    click_target_interval_s = max(0.0, float(combat.get("click_target_interval_s", 0.22)))
    click_button_raw = str(combat.get("click_button", "left")).strip().lower()
    click_button = click_button_raw if click_button_raw in {"left", "right", "middle"} else "left"
    click_hold_s = max(0.0, float(combat.get("click_hold_s", 0.04)))
    click_offset_x_px = int(combat.get("click_target_offset_x_px", 0))
    click_offset_y_px = int(combat.get("click_target_offset_y_px", 0))
    attack_key = str(combat.get("attack_key", "space")).strip()
    attack_interval_s = max(0.0, float(combat.get("attack_interval_s", 0.25)))

    forward_key = str(
        simple.get("forward_key", navigation.get("search_forward_key", "w"))
    ).strip()
    backward_key = str(simple.get("backward_key", "s")).strip()
    move_hold_s = max(0.05, float(simple.get("move_hold_s", 0.60)))
    move_pause_s = max(0.0, float(simple.get("move_pause_s", 0.08)))
    move_order = [key for key in (forward_key, backward_key) if key]
    if not move_order:
        move_order = ["w", "s"]

    try:
        target_fps = float(detection.get("target_fps", 0.0))
    except (TypeError, ValueError):
        target_fps = 0.0
    target_frame_s = (1.0 / target_fps) if target_fps > 0 else 0.0
    loop_sleep_s = max(0.0, float(detection.get("loop_sleep_s", 0.002)))
    fps_log_interval_s = max(0.2, float(detection.get("fps_log_interval_s", 1.0)))

    controller: InputController | None = None
    if not preview_only:
        controller = _create_controller(config)
        backend_line = f"[INFO] input_backend={controller.backend_name}"
        if controller.click_backend_name != controller.backend_name:
            backend_line += f" click_backend={controller.click_backend_name}"
        print(backend_line)

    state = "SEARCH"
    last_seen_target = 0.0
    last_target_click = 0.0
    last_attack = 0.0

    move_index = 0
    move_key_down: str | None = None
    move_key_down_ts = 0.0
    move_next_allowed_ts = 0.0

    t0 = time.perf_counter()
    frame_count = 0
    last_fps_log = t0

    print(
        "[INFO] simple_mode "
        f"targets={len(targets)} move={move_order} hold={move_hold_s:.2f}s "
        f"pause={move_pause_s:.2f}s lost_timeout={hold_target_timeout_s:.2f}s "
        f"click_on_detect={'on' if click_on_detect else 'off'} preview={show_preview}"
    )

    def release_move_key() -> None:
        nonlocal move_key_down
        if controller is None or move_key_down is None:
            return
        controller.key_up(move_key_down)
        move_key_down = None

    with mss.mss() as sct:
        try:
            while True:
                frame_start = time.perf_counter()
                screenshot = np.array(sct.grab(region))
                frame_bgr = screenshot[:, :, :3]
                frame_gray = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY)

                matches = find_target_matches(frame_gray, targets, templates)
                best_match = pick_match(
                    matches=matches,
                    region_width=region["width"],
                    region_height=region["height"],
                    prefer_center=prefer_center_target,
                )

                now = time.perf_counter()
                if best_match is not None:
                    last_seen_target = now
                    if state != "ENGAGE":
                        state = "ENGAGE"
                        print(
                            f"[STATE] ENGAGE target={best_match.name} score={best_match.score:.3f}"
                        )
                elif state == "ENGAGE" and (now - last_seen_target) <= hold_target_timeout_s:
                    pass
                else:
                    if state != "SEARCH":
                        state = "SEARCH"
                        print("[STATE] SEARCH")

                if controller is not None and (not preview_only):
                    if state == "ENGAGE":
                        release_move_key()
                        if best_match is not None:
                            if click_on_detect and (now - last_target_click) >= click_target_interval_s:
                                center_x, center_y = match_center_local(best_match)
                                click_x_local = center_x + click_offset_x_px
                                click_y_local = center_y + click_offset_y_px
                                click_x_local = max(0, min(region["width"] - 1, click_x_local))
                                click_y_local = max(0, min(region["height"] - 1, click_y_local))
                                click_abs_x = region["left"] + click_x_local
                                click_abs_y = region["top"] + click_y_local
                                controller.click(
                                    x=click_abs_x,
                                    y=click_abs_y,
                                    button=click_button,
                                    hold_s=click_hold_s,
                                )
                                last_target_click = now
                            if attack_key and (now - last_attack) >= attack_interval_s:
                                controller.press(attack_key)
                                last_attack = now
                    else:
                        if move_key_down is not None and (now - move_key_down_ts) >= move_hold_s:
                            release_move_key()
                            move_next_allowed_ts = now + move_pause_s
                        elif move_key_down is None and now >= move_next_allowed_ts:
                            next_key = move_order[move_index % len(move_order)]
                            move_index += 1
                            controller.key_down(next_key)
                            move_key_down = next_key
                            move_key_down_ts = now

                if show_preview:
                    ui_state = state
                    text_color = (0, 255, 0) if state == "ENGAGE" else (0, 200, 255)
                    cv2.putText(
                        frame_bgr,
                        f"STATE: {ui_state}  MATCHES: {len(matches)}",
                        (10, 26),
                        cv2.FONT_HERSHEY_SIMPLEX,
                        0.7,
                        text_color,
                        2,
                        cv2.LINE_AA,
                    )
                    for idx, match in enumerate(matches[:3]):
                        x1, y1 = match.top_left
                        x2, y2 = x1 + match.width, y1 + match.height
                        box_color = (0, 255, 0) if idx == 0 else (255, 180, 0)
                        cv2.rectangle(frame_bgr, (x1, y1), (x2, y2), box_color, 2)
                        cv2.putText(
                            frame_bgr,
                            f"{match.name} {match.score:.2f}",
                            (x1, max(20, y1 - 8)),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.5,
                            box_color,
                            1,
                            cv2.LINE_AA,
                        )
                    cv2.imshow("bot_simple_preview", frame_bgr)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        break

                frame_count += 1
                if now - last_fps_log >= fps_log_interval_s:
                    elapsed = now - t0
                    fps = frame_count / elapsed if elapsed > 0 else 0.0
                    print(f"[INFO] STATE={state} FPS~{fps:.1f}")
                    last_fps_log = now

                if target_frame_s > 0:
                    elapsed_loop_s = time.perf_counter() - frame_start
                    remaining_s = target_frame_s - elapsed_loop_s
                    if remaining_s > 0:
                        time.sleep(remaining_s)
                elif loop_sleep_s > 0:
                    time.sleep(loop_sleep_s)
        finally:
            if controller is not None and move_key_down is not None:
                try:
                    controller.key_up(move_key_down)
                except Exception:
                    pass
            if show_preview:
                cv2.destroyAllWindows()


def main() -> None:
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
    show_preview = (
        True
        if preview_only
        else (bool(config.get("preview", False)) if args.preview is None else bool(args.preview))
    )

    print(
        "[INFO] start_simple "
        f"region=({region['left']},{region['top']},{region['width']},{region['height']}) "
        f"preview={show_preview} preview_only={preview_only} config={config_path}"
    )
    run_bot(region=region, config=config, show_preview=show_preview, preview_only=preview_only)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n[INFO] Zatrzymano (Ctrl+C).")
