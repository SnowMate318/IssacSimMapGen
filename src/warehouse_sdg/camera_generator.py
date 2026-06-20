from __future__ import annotations

import random
from typing import Any

from .random_utils import weighted_choice


def generate_frame_plan(
    config: dict[str, Any],
    layout: dict[str, Any],
    scenario: dict[str, Any],
) -> list[dict[str, Any]]:
    rng = random.Random(int(scenario["seed"]) + 271)
    frames: list[dict[str, Any]] = []
    cameras_per_lighting = int(config["dataset"]["cameras_per_lighting"])
    resolution = tuple(int(value) for value in config["camera"]["resolution"])

    for lighting in scenario["lighting"]:
        for camera_index in range(1, cameras_per_lighting + 1):
            profile = weighted_choice(rng, config["camera"]["profile_weights"])
            camera = _sample_camera(rng, profile, layout, scenario["stratum"], resolution, config)
            frame_index = len(frames) + 1
            frames.append(
                {
                    "frame_id": f"{scenario['id']}_frame_{frame_index:04d}",
                    "layout_id": layout["id"],
                    "scenario_id": scenario["id"],
                    "split": layout["split"],
                    "lighting_id": lighting["id"],
                    "camera_id": f"camera_{frame_index:04d}",
                    "camera_profile": profile,
                    "camera": camera,
                    "resolution": list(resolution),
                }
            )

    return frames


def _sample_camera(
    rng: random.Random,
    profile: str,
    layout: dict[str, Any],
    stratum: dict[str, str],
    resolution: tuple[int, int],
    config: dict[str, Any],
) -> dict[str, Any]:
    width = float(layout["dimensions"]["width_m"])
    length = float(layout["dimensions"]["length_m"])
    ceiling_height = float(layout["dimensions"]["ceiling_height_m"])

    distance_scale = {
        "near": 0.22,
        "middle": 0.36,
        "far": 0.48,
    }[stratum["camera_distance"]]

    x = rng.uniform(-width * distance_scale, width * distance_scale)
    y = rng.uniform(-length * distance_scale, length * distance_scale)
    yaw = rng.uniform(-180.0, 180.0)

    if profile == "ceiling":
        z = rng.uniform(max(3.0, ceiling_height * 0.65), ceiling_height * 0.95)
        pitch = rng.uniform(-90.0, -65.0)
        roll = rng.uniform(-5.0, 5.0)
    elif profile == "robot":
        z = rng.uniform(0.4, 1.5)
        pitch = rng.uniform(-15.0, 15.0)
        roll = rng.uniform(-3.0, 3.0)
    else:
        z = rng.uniform(1.4, 1.9)
        pitch = rng.uniform(-25.0, 20.0)
        roll = rng.uniform(-4.0, 4.0)

    focal_length = round(rng.uniform(18.0, 35.0), 3)
    focus_distance = round(rng.uniform(3.0, 25.0), 3)
    camera = {
        "position": [round(x, 3), round(y, 3), round(z, 3)],
        "rotation": [round(pitch, 3), round(roll, 3), round(yaw, 3)],
        "focal_length": focal_length,
        "focus_distance": focus_distance,
        "horizontal_aperture_mm": 20.955,
        "vertical_aperture_mm": round(20.955 * resolution[1] / resolution[0], 6),
    }
    camera["model"] = _sample_camera_model(rng, profile, resolution, config)
    return camera


def _sample_camera_model(
    rng: random.Random,
    profile: str,
    resolution: tuple[int, int],
    config: dict[str, Any],
) -> dict[str, Any]:
    model_weights = config.get("camera", {}).get("model_weights", {})
    weights = model_weights.get(profile) or {"pinhole": 1.0}
    model_name = weighted_choice(rng, weights)
    width, height = resolution

    if model_name != "fisheyeOpenCV":
        return {
            "projection_type": "pinhole",
            "distortion_model": "pinhole",
        }

    cx = round(width * rng.uniform(0.485, 0.515), 6)
    cy = round(height * rng.uniform(0.485, 0.515), 6)
    fx = round(width * rng.uniform(0.28, 0.36), 6)
    fy = round(fx * rng.uniform(0.97, 1.03), 6)
    return {
        "projection_type": "fisheyeOpenCV",
        "distortion_model": "opencvFisheye",
        "image_size": [width, height],
        "cx": cx,
        "cy": cy,
        "fx": fx,
        "fy": fy,
        "k1": round(rng.uniform(0.01, 0.06), 6),
        "k2": round(rng.uniform(-0.01, 0.02), 6),
        "k3": round(rng.uniform(-0.01, 0.01), 6),
        "k4": round(rng.uniform(-0.002, 0.002), 6),
    }
