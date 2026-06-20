from __future__ import annotations

import random
from typing import Any

from .config import split_for_layout
from .random_utils import int_range, uniform_range


ZONE_NAMES = (
    "rack_zone",
    "rack_front",
    "aisle",
    "loading_zone",
    "forklift_lane",
    "storage_zone",
    "hazard_zone",
)


def generate_layouts(config: dict[str, Any]) -> list[dict[str, Any]]:
    dataset = config["dataset"]
    layout_config = config["layout"]
    source_scenes = _source_scenes(config)
    base_seed = int(dataset["seed"])
    layouts: list[dict[str, Any]] = []

    for layout_index in range(1, int(dataset["num_layouts"]) + 1):
        rng = random.Random(base_seed + layout_index * 1009)
        width = uniform_range(rng, layout_config["width_m"])
        length = uniform_range(rng, layout_config["length_m"])
        ceiling_height = uniform_range(rng, layout_config["ceiling_height_m"])
        aisle_width = uniform_range(rng, layout_config["aisle_width_m"])
        rack_rows = int_range(rng, layout_config["rack_rows"])
        racks_per_row = int_range(rng, layout_config["racks_per_row"])
        cross_aisles = int_range(rng, layout_config["cross_aisles"])
        source_scene = _choose_source_scene(rng, source_scenes)

        layout = {
            "index": layout_index,
            "id": f"layout_{layout_index:03d}",
            "split": split_for_layout(config, layout_index),
            "environment_mode": "procedural_shell",
            "source_scene": source_scene["usd"],
            "source_scene_prim_path": source_scene.get("prim_path", ""),
            "source_scene_offset": source_scene.get("offset", [0.0, 0.0, 0.0]),
            "source_scene_rack_fixed": False,
            "dimensions": {
                "width_m": round(width, 3),
                "length_m": round(length, 3),
                "ceiling_height_m": round(ceiling_height, 3),
            },
            "rack_layout": {
                "rack_rows": rack_rows,
                "racks_per_row": racks_per_row,
                "aisle_width_m": round(aisle_width, 3),
                "cross_aisles": cross_aisles,
            },
            "spawn_zones": _make_spawn_zones(width, length, aisle_width),
        }
        layouts.append(layout)

    return layouts


def _source_scenes(config: dict[str, Any]) -> list[dict[str, Any]]:
    configured = config.get("source_scene_roots")
    if configured:
        return [dict(item) for item in configured]
    return [{"usd": name, "prim_path": "", "weight": 1.0, "rack_fixed": True} for name in config["source_usds"]]


def _choose_source_scene(rng: random.Random, scenes: list[dict[str, Any]]) -> dict[str, Any]:
    total = sum(max(0.0, float(scene.get("weight", 1.0))) for scene in scenes)
    if total <= 0.0:
        return dict(scenes[0])

    threshold = rng.random() * total
    running = 0.0
    for scene in scenes:
        running += max(0.0, float(scene.get("weight", 1.0)))
        if threshold <= running:
            return dict(scene)
    return dict(scenes[-1])


def _make_spawn_zones(width: float, length: float, aisle_width: float) -> dict[str, dict[str, Any]]:
    zones = {
        "rack_zone": {
            "center": [0.0, 0.0, 0.05],
            "size": [width * 0.90, length * 0.96, 0.10],
        },
        "rack_front": {
            "center": [-width * 0.20, 0.0, 0.05],
            "size": [width * 0.55, length * 0.65, 0.10],
        },
        "aisle": {
            "center": [0.0, 0.0, 0.05],
            "size": [max(aisle_width, width * 0.16), length * 0.82, 0.10],
        },
        "loading_zone": {
            "center": [width * 0.10, -length * 0.40, 0.05],
            "size": [width * 0.50, length * 0.18, 0.10],
        },
        "forklift_lane": {
            "center": [width * 0.24, 0.0, 0.05],
            "size": [max(aisle_width * 1.4, width * 0.18), length * 0.72, 0.10],
        },
        "storage_zone": {
            "center": [-width * 0.32, length * 0.22, 0.05],
            "size": [width * 0.32, length * 0.36, 0.10],
        },
        "hazard_zone": {
            "center": [width * 0.24, length * 0.26, 0.05],
            "size": [width * 0.26, length * 0.20, 0.10],
        },
    }

    return {name: _round_zone(zone) for name, zone in zones.items()}


def _round_zone(zone: dict[str, Any]) -> dict[str, Any]:
    return {
        "center": [round(float(value), 3) for value in zone["center"]],
        "size": [round(float(value), 3) for value in zone["size"]],
    }
