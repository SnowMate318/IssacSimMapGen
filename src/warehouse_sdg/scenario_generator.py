from __future__ import annotations

import itertools
import random
from typing import Any

from .random_utils import uniform_range, weighted_choice


SCENARIO_PROFILES: dict[str, dict[str, Any]] = {
    "normal_operation": {
        "description": "organized racks, pallets, and low occlusion",
        "counts": {"rack": [6, 12], "pallet": [5, 12], "box": [20, 45], "forklift": [0, 1], "cone": [0, 2], "sign": [0, 2], "obstacle": [0, 1], "worker": [0, 2], "robot": [0, 1]},
        "states": {"fallen_ratio": 0.00, "tilted_ratio": 0.03, "aisle_blockage": 0.10},
    },
    "busy_operation": {
        "description": "many pallets, forklifts, boxes, and high occlusion",
        "counts": {"rack": [8, 18], "pallet": [10, 24], "box": [45, 100], "forklift": [1, 3], "cone": [0, 4], "sign": [1, 4], "obstacle": [1, 4], "worker": [1, 4], "robot": [1, 3]},
        "states": {"fallen_ratio": 0.02, "tilted_ratio": 0.08, "aisle_blockage": 0.35},
    },
    "cluttered_aisle": {
        "description": "partially blocked aisle with dropped boxes and empty pallets",
        "counts": {"rack": [3, 10], "pallet": [8, 20], "box": [35, 90], "forklift": [0, 2], "cone": [1, 5], "sign": [1, 4], "obstacle": [4, 12], "worker": [0, 2], "robot": [0, 2]},
        "states": {"fallen_ratio": 0.15, "tilted_ratio": 0.15, "aisle_blockage": 0.65},
    },
    "low_light": {
        "description": "some lights disabled with exposure and noise changes",
        "counts": {"rack": [5, 14], "pallet": [5, 18], "box": [20, 70], "forklift": [0, 2], "cone": [0, 3], "sign": [0, 3], "obstacle": [0, 5], "worker": [0, 2], "robot": [0, 2]},
        "states": {"fallen_ratio": 0.03, "tilted_ratio": 0.08, "aisle_blockage": 0.25},
    },
    "rare_hazard": {
        "description": "fallen load, warning props, and abnormal placements",
        "counts": {"rack": [4, 12], "pallet": [8, 22], "box": [40, 110], "forklift": [0, 2], "cone": [3, 8], "sign": [2, 6], "obstacle": [6, 16], "worker": [0, 1], "robot": [0, 2]},
        "states": {"fallen_ratio": 0.22, "tilted_ratio": 0.25, "aisle_blockage": 0.75},
    },
    "nearly_empty": {
        "description": "few objects and long empty aisles",
        "counts": {"rack": [0, 2], "pallet": [0, 5], "box": [0, 12], "forklift": [0, 1], "cone": [0, 1], "sign": [0, 1], "obstacle": [0, 1], "worker": [0, 1], "robot": [0, 1]},
        "states": {"fallen_ratio": 0.00, "tilted_ratio": 0.00, "aisle_blockage": 0.02},
    },
}

BRIGHTNESS_WEIGHTS = {
    "default": {"medium": 0.80, "bright": 0.10, "dark": 0.10},
    "low_light": {"medium": 0.45, "bright": 0.05, "dark": 0.50},
}


def generate_scenarios(config: dict[str, Any], layouts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    dataset = config["dataset"]
    base_seed = int(dataset["seed"])
    scenarios_per_layout = int(dataset["scenarios_per_layout"])
    strata = _strata_cycle(config)
    scenarios: list[dict[str, Any]] = []

    for layout in layouts:
        for scenario_number in range(1, scenarios_per_layout + 1):
            seed = base_seed + layout["index"] * 100000 + scenario_number * 917
            rng = random.Random(seed)
            scenario_type = weighted_choice(rng, config["scenario_probability"])
            randomization = weighted_choice(rng, config["randomization"])
            stratum = strata[(len(scenarios)) % len(strata)]

            scenario = {
                "id": f"{layout['id']}_scenario_{scenario_number:03d}",
                "layout_id": layout["id"],
                "layout_index": layout["index"],
                "split": layout["split"],
                "scenario_index": scenario_number,
                "seed": seed,
                "scenario_type": scenario_type,
                "randomization": randomization,
                "stratum": stratum,
                "profile": SCENARIO_PROFILES[scenario_type],
                "scene_policy": {
                    "base_environment": "procedural_shell",
                    "source_asset_catalog": layout.get("source_scene"),
                    "source_asset_catalog_prim_path": layout.get("source_scene_prim_path", ""),
                    "rack_fixed": False,
                    "content_variation": "generated_rack_layout_and_contents",
                },
                "lighting": _make_lighting_conditions(config, scenario_type, stratum, seed),
            }
            scenarios.append(scenario)

    return scenarios


def _strata_cycle(config: dict[str, Any]) -> list[dict[str, str]]:
    strata = config["strata"]
    keys = ["brightness", "object_density", "occlusion", "camera_distance"]
    values = [strata[key] for key in keys]
    return [dict(zip(keys, combo)) for combo in itertools.product(*values)]


def _make_lighting_conditions(
    config: dict[str, Any],
    scenario_type: str,
    stratum: dict[str, str],
    seed: int,
) -> list[dict[str, Any]]:
    count = int(config["dataset"]["lighting_per_scenario"])
    rng = random.Random(seed + 31)
    result: list[dict[str, Any]] = []
    baseline = _source_baseline_intensity(config)

    for index in range(1, count + 1):
        brightness = _sample_brightness(rng, scenario_type)

        if brightness == "bright":
            intensity = baseline * uniform_range(rng, [1.08, 1.25])
            exposure = uniform_range(rng, [0.0, 0.12])
            active_ratio = uniform_range(rng, [0.95, 1.0])
        elif brightness == "dark":
            intensity = baseline * uniform_range(rng, [0.55, 0.78])
            exposure = uniform_range(rng, [-0.20, 0.0])
            active_ratio = uniform_range(rng, [0.72, 0.92])
        else:
            intensity = baseline * uniform_range(rng, [0.88, 1.05])
            exposure = uniform_range(rng, [-0.06, 0.06])
            active_ratio = uniform_range(rng, [0.90, 1.0])

        result.append(
            {
                "id": f"lighting_{index:03d}",
                "brightness": brightness,
                "brightness_stratum": stratum["brightness"],
                "active_light_ratio": round(active_ratio, 3),
                "intensity": round(intensity, 3),
                "source_baseline_intensity": round(baseline, 3),
                "brightness_mode": "source_relative",
                "color_temperature_k": round(uniform_range(rng, [3000.0, 7000.0]), 3),
                "exposure": round(exposure, 3),
            }
        )

    return result


def _sample_brightness(rng: random.Random, scenario_type: str) -> str:
    weights = BRIGHTNESS_WEIGHTS["low_light"] if scenario_type == "low_light" else BRIGHTNESS_WEIGHTS["default"]
    return weighted_choice(rng, weights)


def _source_baseline_intensity(config: dict[str, Any]) -> float:
    baseline = config.get("lighting", {}).get("source_baseline_intensity", 400000.0)
    try:
        value = float(baseline)
    except (TypeError, ValueError):
        value = 400000.0
    return max(1000.0, value)
