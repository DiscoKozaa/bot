from __future__ import annotations

import argparse
from pathlib import Path
from typing import Iterable

import cv2
import mss
import numpy as np

from config_utils import load_config
from matching_utils import load_targets


def capture_region(region: dict[str, int]) -> np.ndarray:
    with mss.mss() as sct:
        frame = sct.grab(region)
        frame_bgr = cv2.cvtColor(np.array(frame), cv2.COLOR_BGRA2BGR)
        return frame_bgr


def load_screen(path: Path) -> np.ndarray:
    image = cv2.imread(str(path))
    if image is None:
        raise SystemExit(f"Nie udalo sie wczytac obrazu: {path}")
    return image


def make_heatmap(result: np.ndarray, base_shape: tuple[int, int, int]) -> np.ndarray:
    normalized = np.uint8(255 * (result - result.min()) / (result.ptp() + 1e-8))
    resized = cv2.resize(normalized, (base_shape[1], base_shape[0]))
    heat = cv2.applyColorMap(resized, cv2.COLORMAP_JET)
    return heat


def show_candidate(
    base_bgr: np.ndarray,
    result: np.ndarray,
    match_loc: tuple[int, int],
    template_size: tuple[int, int],
    target_name: str,
    template_path: Path,
    score: float,
) -> None:
    heatmap = make_heatmap(result, base_bgr.shape)
    overlay = cv2.addWeighted(base_bgr, 0.55, heatmap, 0.45, 0)
    x, y = match_loc
    w, h = template_size
    p1 = (int(x), int(y))
    p2 = (int(x + w), int(y + h))
    cv2.rectangle(overlay, p1, p2, (255, 255, 255), 2)
    text = f"{target_name} {template_path.name} score={score:.3f}"
    cv2.putText(overlay, text, (p1[0], max(15, p1[1] - 8)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    cv2.imshow(f"{target_name} – {template_path.name}", overlay)


def inspect_templates(
    screenshot: np.ndarray,
    template_pairs: Iterable[tuple[str, Path]],
    threshold: float | None,
) -> None:
    gray = cv2.cvtColor(screenshot, cv2.COLOR_BGR2GRAY)
    current_target: str | None = None
    for target_name, template_path in template_pairs:
        if target_name != current_target:
            print(f"\n== {target_name} ==")
            current_target = target_name
        template = cv2.imread(str(template_path), cv2.IMREAD_GRAYSCALE)
        if template is None:
            print(f"[WARN] Nie można wczytać template: {template_path}")
            continue
        result = cv2.matchTemplate(gray, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(result)
        if threshold is not None and max_val < threshold:
            print(f"  {template_path.name}: score={max_val:.3f} < threshold {threshold:.3f}")
            continue
        print(f"  {template_path.name}: score={max_val:.3f} @ {max_loc}")
        show_candidate(screenshot, result, max_loc, template.shape[::-1], target_name, template_path, max_val)
    cv2.waitKey(0)
    cv2.destroyAllWindows()


def gather_template_paths(config: dict, config_dir: Path, names: list[str]) -> list[tuple[str, Path]]:
    pairs: list[tuple[str, Path]] = []
    targets = load_targets(config, config_dir)
    for target in targets:
        if target.name not in names:
            continue
        for path in target.file_paths:
            pairs.append((target.name, path))
    return pairs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect target matching with heatmap")
    parser.add_argument("--config", type=Path, default=Path("bot_config.json"))
    parser.add_argument("--target", action="append", help="Target name to inspect")
    parser.add_argument("--screenshot", type=Path, help="Screenshot path (PNG/JPG)")
    parser.add_argument("--left", type=int)
    parser.add_argument("--top", type=int)
    parser.add_argument("--width", type=int)
    parser.add_argument("--height", type=int)
    parser.add_argument("--threshold", type=float, help="Visualize only matches >= threshold")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    config = load_config(args.config)
    region_cfg = config.get("region", {})
    region = {
        "left": args.left if args.left is not None else int(region_cfg.get("left", 0)),
        "top": args.top if args.top is not None else int(region_cfg.get("top", 0)),
        "width": args.width if args.width is not None else int(region_cfg.get("width", 0)),
        "height": args.height if args.height is not None else int(region_cfg.get("height", 0)),
    }
    if args.screenshot:
        screenshot = load_screen(args.screenshot)
    else:
        screenshot = capture_region(region)
    if args.target:
        names = [str(entry).strip() for entry in args.target if str(entry).strip()]
    else:
        names = [str(target.get("name", f"target_{idx}")) for idx, target in enumerate(config.get("targets", []))]
    template_paths = gather_template_paths(config, args.config.parent, names)
    if not template_paths:
        raise SystemExit("Brak templatek dla wybranych targetów.")
    inspect_templates(screenshot, template_paths, args.threshold)


if __name__ == "__main__":
    main()
