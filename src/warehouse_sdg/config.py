from __future__ import annotations

import json
from pathlib import Path
from typing import Any


DEFAULT_SOURCE_ASSETS = {
    "require_complete_bundle": True,
    "max_unresolved_references": 0,
    "required_structure": ["floor", "wall", "ceiling", "light"],
}

DEFAULT_CAMERA_MODEL_WEIGHTS = {
    "ceiling": {"fisheyeOpenCV": 0.85, "pinhole": 0.15},
    "robot": {"pinhole": 1.0},
    "worker": {"pinhole": 1.0},
}


def load_config(path: str | Path) -> dict[str, Any]:
    config_path = Path(path).resolve()
    text = config_path.read_text(encoding="utf-8-sig")

    try:
        config = json.loads(text)
    except json.JSONDecodeError:
        try:
            import yaml  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                f"{config_path} is not JSON-compatible YAML and PyYAML is not installed."
            ) from exc
        config = yaml.safe_load(text)

    _apply_defaults(config)
    config["_config_path"] = str(config_path)
    return config


def resolve_source_usds(config: dict[str, Any]) -> list[Path]:
    source_dir = Path(config["paths"]["source_usd_dir"])
    return [(source_dir / name).resolve() for name in config["source_usds"]]


def output_root(config: dict[str, Any]) -> Path:
    return Path(config["paths"]["output_root"]).resolve()


def split_for_layout(config: dict[str, Any], layout_index: int) -> str:
    for split_name, bounds in config["split"].items():
        start, end = int(bounds[0]), int(bounds[1])
        if start <= layout_index <= end:
            return split_name
    return "unassigned"


def _apply_defaults(config: dict[str, Any]) -> None:
    source_assets = config.setdefault("source_assets", {})
    for key, value in DEFAULT_SOURCE_ASSETS.items():
        source_assets.setdefault(key, value)

    camera = config.setdefault("camera", {})
    model_weights = camera.setdefault("model_weights", {})
    for profile, defaults in DEFAULT_CAMERA_MODEL_WEIGHTS.items():
        profile_weights = model_weights.setdefault(profile, {})
        for key, value in defaults.items():
            profile_weights.setdefault(key, value)
