from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np


@dataclass
class TargetSpec:
    name: str
    file_paths: list[Path]
    threshold: float
    category: str = "metin"


@dataclass
class MatchResult:
    name: str
    score: float
    top_left: tuple[int, int]
    width: int
    height: int
    template_path: Path | None = None


def load_targets(config: dict[str, Any], config_dir: Path) -> list[TargetSpec]:
    targets_raw = config.get("targets", [])
    if not isinstance(targets_raw, list):
        raise SystemExit("Pole 'targets' w configu musi byc lista.")

    targets: list[TargetSpec] = []
    for index, item in enumerate(targets_raw):
        if not isinstance(item, dict):
            print(f"[WARN] targets[{index}] nie jest obiektem - pomijam.")
            continue
        name = str(item.get("name", f"target_{index}")).strip()
        threshold = float(item.get("threshold", 0.85))
        category = str(item.get("category", "metin")).strip().lower() or "metin"
        files_value = item.get("files")
        file_value = str(item.get("file", "")).strip()
        paths: list[str] = []
        if isinstance(files_value, list):
            paths.extend(str(entry).strip() for entry in files_value if str(entry).strip())
        elif file_value:
            paths.append(file_value)
        if not paths:
            print(f"[WARN] targets[{index}] nie ma żadnych plików - pomijam.")
            continue
        resolved_paths: list[Path] = []
        for path in paths:
            file_path = Path(path)
            if not file_path.is_absolute():
                file_path = (config_dir / file_path).resolve()
            resolved_paths.append(file_path)
        targets.append(
            TargetSpec(name=name, file_paths=resolved_paths, threshold=threshold, category=category)
        )
    return targets


def load_target_images(targets: list[TargetSpec]) -> dict[str, list[tuple[np.ndarray, Path]]]:
    loaded: dict[str, list[tuple[np.ndarray, Path]]] = {}
    for target in targets:
        templates: list[tuple[np.ndarray, Path]] = []
        for file_path in target.file_paths:
            buf = np.fromfile(str(file_path), dtype=np.uint8)
            image = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
            if image is None:
                print(f"[WARN] Brak template: {file_path}")
                continue
            templates.append((image, file_path))
        if templates:
            loaded[target.name] = templates
    return loaded


def find_target_matches(
    frame_gray: np.ndarray,
    targets: list[TargetSpec],
    templates: dict[str, list[tuple[np.ndarray, Path]]],
) -> list[MatchResult]:
    matches: list[MatchResult] = []
    for target in targets:
        template_set = templates.get(target.name)
        if not template_set:
            continue
        for template_image, template_path in template_set:
            result = cv2.matchTemplate(frame_gray, template_image, cv2.TM_CCOEFF_NORMED)
            hr, wr = template_image.shape
            while True:
                _, max_val, _, max_loc = cv2.minMaxLoc(result)
                if max_val < target.threshold:
                    break
                x, y = max_loc
                candidate = MatchResult(
                    name=target.name,
                    score=float(max_val),
                    top_left=(int(x), int(y)),
                    width=wr,
                    height=hr,
                    template_path=template_path,
                )
                matches.append(candidate)
                y1 = max(0, y - hr // 2)
                x1 = max(0, x - wr // 2)
                y2 = min(result.shape[0], y1 + hr)
                x2 = min(result.shape[1], x1 + wr)
                result[y1:y2, x1:x2] = -1.0
    matches.sort(key=lambda match: match.score, reverse=True)
    return matches
