from __future__ import annotations

import math
import random
from typing import Any

from .asset_registry import pick_asset


ALLOWED_ZONES: dict[str, tuple[str, ...]] = {
    "rack": ("rack_zone",),
    "pallet": ("rack_front", "loading_zone", "storage_zone"),
    "box": ("rack_front", "storage_zone", "loading_zone", "hazard_zone"),
    "forklift": ("forklift_lane", "loading_zone", "aisle"),
    "cone": ("hazard_zone", "aisle", "forklift_lane"),
    "sign": ("hazard_zone", "aisle", "loading_zone"),
    "obstacle": ("hazard_zone", "aisle", "loading_zone"),
    "worker": ("aisle", "loading_zone", "storage_zone"),
    "robot": ("aisle", "forklift_lane", "loading_zone"),
}

CLASS_DIMENSIONS: dict[str, tuple[float, float, float]] = {
    "rack": (1.1, 4.0, 4.5),
    "pallet": (1.2, 1.0, 0.15),
    "box": (0.45, 0.45, 0.45),
    "forklift": (1.4, 2.4, 1.8),
    "cone": (0.35, 0.35, 0.75),
    "sign": (0.6, 0.12, 0.9),
    "obstacle": (0.8, 0.6, 0.4),
    "worker": (0.5, 0.5, 1.7),
    "robot": (0.7, 0.9, 0.45),
}

DENSITY_MULTIPLIERS = {
    "low": 0.55,
    "medium": 1.0,
    "high": 1.45,
}

OCCLUSION_CLUSTER_PROBABILITY = {
    "low": 0.10,
    "medium": 0.35,
    "high": 0.70,
}

RACK_SHELF_THICKNESS_M = 0.12
OCCLUSION_ZONES = ("aisle", "hazard_zone", "loading_zone", "forklift_lane")
RACK_CONTENT_PROBABILITY = {
    "normal_operation": 0.98,
    "busy_operation": 0.99,
    "cluttered_aisle": 0.82,
    "low_light": 0.95,
    "rare_hazard": 0.84,
    "nearly_empty": 0.25,
}
RACK_LAYOUT_FILL_RATIO = {
    "normal_operation": 0.55,
    "busy_operation": 0.75,
    "cluttered_aisle": 0.45,
    "low_light": 0.55,
    "rare_hazard": 0.50,
    "nearly_empty": 0.04,
}
RACK_DENSITY_MULTIPLIERS = {
    "low": 0.75,
    "medium": 1.0,
    "high": 1.20,
}
RACK_CONTENT_BOXES_PER_RACK = {
    "normal_operation": 6.0,
    "busy_operation": 9.0,
    "cluttered_aisle": 4.5,
    "low_light": 6.0,
    "rare_hazard": 5.0,
    "nearly_empty": 1.0,
}
MAX_RACKS_PER_SCENARIO = 42
RACK_ROW_GAP_M = 2.0
RACK_COLUMN_GAP_M = 0.06
RACK_END_CAP_MAX_COUNT = 3


def sample_objects(
    config: dict[str, Any],
    layout: dict[str, Any],
    scenario: dict[str, Any],
    registry: dict[str, Any],
) -> list[dict[str, Any]]:
    rng = random.Random(int(scenario["seed"]) + 137)
    count_scale = float(config.get("objects", {}).get("count_scale", 1.0))
    allow_unresolved = bool(config.get("objects", {}).get("allow_unresolved_source_assets", False))
    use_source_assets = bool(config.get("objects", {}).get("use_source_assets", False))
    use_source_assets = use_source_assets and (allow_unresolved or not registry.get("has_unresolved_references", False))
    proxy_fallback = bool(config.get("objects", {}).get("proxy_fallback", False))

    profile = scenario["profile"]
    stratum = scenario.get("stratum", {})
    density = stratum.get("object_density", "medium")
    occlusion = stratum.get("occlusion", "medium")
    density_multiplier = DENSITY_MULTIPLIERS.get(density, 1.0)
    cluster_probability = OCCLUSION_CLUSTER_PROBABILITY.get(occlusion, 0.35)
    cluster_radius = float(config.get("objects", {}).get("occlusion_cluster_radius_m", 1.25))
    cluster_anchors = _make_cluster_anchors(rng, layout, cluster_radius)

    objects: list[dict[str, Any]] = []
    rack_anchors: list[dict[str, Any]] = []
    floor_footprints: list[tuple[float, float, float, float]] = []
    shelf_footprints: dict[str, list[tuple[float, float, float, float]]] = {}

    for class_name, count_bounds in profile["counts"].items():
        raw_count = rng.randint(int(count_bounds[0]), int(count_bounds[1]))
        count = max(0, int(round(raw_count * count_scale * density_multiplier)))
        if count_scale > 0.0 and density_multiplier > 0.0 and raw_count > 0 and count == 0:
            count = 1
        if class_name == "rack":
            count = max(count, _target_rack_count(layout, scenario, density))
        elif class_name == "box":
            count = max(count, _target_rack_content_count(len(rack_anchors), scenario, density))

        for class_index in range(count):
            asset = pick_asset(registry, class_name, class_index) if use_source_assets else None
            if asset is None and not proxy_fallback:
                continue

            accepted: dict[str, Any] | None = None
            for _attempt in range(40):
                scale = _sample_scale(rng, class_name, scenario["randomization"], asset)
                dimensions = _object_dimensions(class_name, scale, asset)

                if class_name == "rack":
                    position, rotation, placement = _sample_rack_pose(rng, layout, scenario, class_index, count, dimensions)
                    footprint = _footprint(position, rotation, dimensions, padding=0.08)
                    if _overlaps_any(footprint, floor_footprints):
                        continue
                    zone_name = "rack_zone"
                    state = {
                        "placement": placement,
                        "support": "floor",
                        "fallen": False,
                        "tilted": False,
                        "aisle_blocking": False,
                    }
                    accepted = {
                        "position": position,
                        "rotation": rotation,
                        "scale": scale,
                        "dimensions": dimensions,
                        "zone_name": zone_name,
                        "state": state,
                        "floor_footprint": footprint,
                        "rack_anchor": {
                            "id": f"rack_{class_index + 1:03d}",
                            "position": position,
                            "rotation": rotation,
                            "dimensions": dimensions,
                        },
                    }
                    break

                if class_name == "box" and _use_rack_shelf(rng, scenario, rack_anchors):
                    zone_name = "rack_zone"
                    position, placement, rack_id = _sample_rack_content_pose(
                        rng,
                        rack_anchors,
                        dimensions,
                        class_index,
                        scenario,
                    )
                    rotation = [0.0, 0.0, round(rng.uniform(-180.0, 180.0), 3)]
                    shelf_key = f"{rack_id}:{round(position[2] - dimensions[2] * 0.5, 1)}"
                    footprint = _footprint(position, rotation, dimensions, padding=0.04)
                    if _overlaps_any(footprint, shelf_footprints.get(shelf_key, [])):
                        continue
                    state = _sample_state(rng, class_name, profile)
                    state["fallen"] = False
                    state["tilted"] = False
                    state.update({"placement": placement, "support": "rack_shelf", "rack_id": rack_id})
                    accepted = {
                        "position": position,
                        "rotation": rotation,
                        "scale": scale,
                        "dimensions": dimensions,
                        "zone_name": zone_name,
                        "state": state,
                        "shelf_key": shelf_key,
                        "shelf_footprint": footprint,
                    }
                    break

                if class_name == "pallet" and _use_pallet_grid(rng, scenario):
                    position, rotation, zone_name, placement = _sample_pallet_grid_pose(
                        rng,
                        layout,
                        scenario,
                        class_index,
                        dimensions,
                    )
                    footprint = _footprint(position, rotation, dimensions, padding=0.08)
                    if _overlaps_any(footprint, floor_footprints):
                        continue
                    state = _sample_state(rng, class_name, profile)
                    state.update({"placement": placement, "support": "floor"})
                    accepted = {
                        "position": position,
                        "rotation": rotation,
                        "scale": scale,
                        "dimensions": dimensions,
                        "zone_name": zone_name,
                        "state": state,
                        "floor_footprint": footprint,
                    }
                    break

                zone_name, clustered = _choose_zone(rng, class_name, cluster_probability)
                cluster_anchor = cluster_anchors.get(zone_name) if clustered else None
                state = _sample_state(rng, class_name, profile)
                rotation = _sample_rotation(rng, class_name, state)
                position, placement = _sample_floor_position(
                    rng,
                    layout,
                    layout["spawn_zones"][zone_name],
                    dimensions,
                    rotation,
                    cluster_anchor=cluster_anchor,
                    cluster_radius=cluster_radius,
                )
                footprint = _footprint(position, rotation, dimensions, padding=0.08)
                if _overlaps_any(footprint, floor_footprints):
                    continue
                state.update({"placement": placement, "support": "floor"})
                accepted = {
                    "position": position,
                    "rotation": rotation,
                    "scale": scale,
                    "dimensions": dimensions,
                    "zone_name": zone_name,
                    "state": state,
                    "floor_footprint": footprint,
                }
                break

            if accepted is None:
                continue

            if "floor_footprint" in accepted:
                floor_footprints.append(accepted["floor_footprint"])
            if "shelf_footprint" in accepted:
                shelf_footprints.setdefault(accepted["shelf_key"], []).append(accepted["shelf_footprint"])
            if "rack_anchor" in accepted:
                rack_anchors.append(accepted["rack_anchor"])

            objects.append(
                {
                    "id": f"{class_name}_{class_index + 1:03d}",
                    "class": class_name,
                    "asset": asset,
                    "zone": accepted["zone_name"],
                    "position": accepted["position"],
                    "rotation": accepted["rotation"],
                    "scale": accepted["scale"],
                    "dimensions": [round(value, 3) for value in accepted["dimensions"]],
                    "state": accepted["state"],
                    "sampling": {
                        "density": density,
                        "density_multiplier": density_multiplier,
                        "occlusion": occlusion,
                    },
                }
            )

    return objects


def _choose_zone(rng: random.Random, class_name: str, cluster_probability: float) -> tuple[str, bool]:
    allowed = ALLOWED_ZONES[class_name]
    clustered_choices = [zone for zone in allowed if zone in OCCLUSION_ZONES]
    if clustered_choices and rng.random() < cluster_probability:
        return rng.choice(clustered_choices), True
    return rng.choice(allowed), False


def _make_cluster_anchors(
    rng: random.Random,
    layout: dict[str, Any],
    cluster_radius: float,
) -> dict[str, list[float]]:
    anchors: dict[str, list[float]] = {}
    for zone_name in OCCLUSION_ZONES:
        zone = layout["spawn_zones"].get(zone_name)
        if not zone:
            continue
        center = zone["center"]
        size = zone["size"]
        anchors[zone_name] = [
            rng.uniform(center[0] - size[0] * 0.25, center[0] + size[0] * 0.25),
            rng.uniform(center[1] - size[1] * 0.25, center[1] + size[1] * 0.25),
            cluster_radius,
        ]
    return anchors


def _target_rack_count(layout: dict[str, Any], scenario: dict[str, Any], density: str) -> int:
    scenario_type = str(scenario.get("scenario_type"))
    rack_layout = layout.get("rack_layout", {})
    layout_capacity = max(0, int(rack_layout.get("rack_rows", 0)) * int(rack_layout.get("racks_per_row", 0)))
    if layout_capacity <= 0:
        return 0

    ratio = RACK_LAYOUT_FILL_RATIO.get(scenario_type, 0.50)
    multiplier = RACK_DENSITY_MULTIPLIERS.get(density, 1.0)
    target = int(round(layout_capacity * ratio * multiplier))
    if scenario_type == "nearly_empty":
        return min(2, target)
    pattern = _rack_pattern(scenario)
    if pattern in {"wall_left", "wall_right"}:
        physical_capacity = _rack_wall_capacity(layout, CLASS_DIMENSIONS["rack"])
    elif pattern == "end_wall":
        physical_capacity = _rack_end_wall_capacity(layout, CLASS_DIMENSIONS["rack"])
    else:
        physical_capacity = _rack_parallel_capacity(layout, CLASS_DIMENSIONS["rack"])
    return min(MAX_RACKS_PER_SCENARIO, physical_capacity, max(6, target))


def _target_rack_content_count(rack_count: int, scenario: dict[str, Any], density: str) -> int:
    if rack_count <= 0:
        return 0
    scenario_type = str(scenario.get("scenario_type"))
    per_rack = RACK_CONTENT_BOXES_PER_RACK.get(scenario_type, 4.0)
    multiplier = RACK_DENSITY_MULTIPLIERS.get(density, 1.0)
    return int(round(rack_count * per_rack * multiplier))


def _sample_rack_pose(
    rng: random.Random,
    layout: dict[str, Any],
    scenario: dict[str, Any],
    class_index: int,
    count: int,
    dimensions: tuple[float, float, float],
) -> tuple[list[float], list[float], str]:
    zone = layout["spawn_zones"]["rack_zone"]
    center = zone["center"]
    size = zone["size"]
    pattern = _rack_pattern(scenario)

    if pattern == "wall_left":
        column_index, columns = _rack_wall_indices(layout, count, class_index, dimensions)
        x = -float(layout["dimensions"]["width_m"]) * 0.5 + dimensions[0] * 0.5 + 0.8
        y = _rack_column_y(center, column_index, columns, dimensions)
        yaw = 0.0
    elif pattern == "wall_right":
        column_index, columns = _rack_wall_indices(layout, count, class_index, dimensions)
        x = float(layout["dimensions"]["width_m"]) * 0.5 - dimensions[0] * 0.5 - 0.8
        y = _rack_column_y(center, column_index, columns, dimensions)
        yaw = 180.0
    elif pattern == "end_wall":
        column_index, columns = _rack_end_wall_indices(layout, count, class_index, dimensions)
        x = _rack_column_x(center, column_index, columns, dimensions)
        y = float(layout["dimensions"]["length_m"]) * 0.5 - dimensions[0] * 0.5 - 0.8
        yaw = 90.0
    else:
        turn_count = _rack_end_cap_count(pattern, count)
        main_count = max(1, count - turn_count)
        if class_index >= main_count:
            turn_index = class_index - main_count
            x = _rack_column_x(center, turn_index, turn_count, dimensions)
            y = center[1] + size[1] * 0.42
            yaw = 90.0
            jitter_scale = 0.18
            x += rng.uniform(-0.18, 0.18) * jitter_scale
            y += rng.uniform(-0.35, 0.35) * jitter_scale
            x, y = _clamp_center_to_floor(layout, x, y, dimensions, [0.0, 0.0, yaw], margin=0.2)
            z = 0.0
            return [round(x, 3), round(y, 3), round(z, 3)], [0.0, 0.0, yaw], f"rack_{pattern}"

        rows, per_row = _rack_grid_shape(layout, main_count, dimensions)
        row_index = class_index % rows
        column_index = class_index // rows
        if rows == 1:
            x = center[0]
        else:
            x = center[0] - size[0] * 0.42 + row_index * (size[0] * 0.84 / (rows - 1))
        if per_row == 1:
            y = center[1]
        else:
            y = _rack_column_y(center, column_index, per_row, dimensions)
        yaw = 0.0

    jitter_scale = 0.35 if count >= 8 else 1.0
    x += rng.uniform(-0.18, 0.18) * jitter_scale
    y += rng.uniform(-0.35, 0.35) * jitter_scale
    x, y = _clamp_center_to_floor(layout, x, y, dimensions, [0.0, 0.0, yaw], margin=0.2)
    z = 0.0
    return [round(x, 3), round(y, 3), round(z, 3)], [0.0, 0.0, yaw], f"rack_{pattern}"


def _rack_parallel_capacity(layout: dict[str, Any], dimensions: tuple[float, float, float]) -> int:
    rows, columns = _rack_grid_shape(layout, MAX_RACKS_PER_SCENARIO, dimensions)
    return max(1, rows * columns)


def _rack_wall_capacity(layout: dict[str, Any], dimensions: tuple[float, float, float]) -> int:
    return _rack_axis_capacity(float(layout["spawn_zones"]["rack_zone"]["size"][1]), dimensions[1])


def _rack_end_wall_capacity(layout: dict[str, Any], dimensions: tuple[float, float, float]) -> int:
    return _rack_axis_capacity(float(layout["spawn_zones"]["rack_zone"]["size"][0]), dimensions[1])


def _rack_axis_capacity(axis_size: float, rack_length: float) -> int:
    return max(1, int(axis_size * 0.84 // (float(rack_length) + RACK_COLUMN_GAP_M)) + 1)


def _rack_grid_shape(
    layout: dict[str, Any],
    count: int,
    dimensions: tuple[float, float, float],
) -> tuple[int, int]:
    zone = layout["spawn_zones"]["rack_zone"]
    max_rows_by_space = max(1, int(float(zone["size"][0]) * 0.84 // (float(dimensions[0]) + RACK_ROW_GAP_M)) + 1)
    max_columns_by_space = max(1, int(float(zone["size"][1]) * 0.84 // (float(dimensions[1]) + RACK_COLUMN_GAP_M)) + 1)
    requested_rows = max(1, int(layout["rack_layout"].get("rack_rows", 1)))
    rows = min(max_rows_by_space, requested_rows, max(1, count))
    columns = max(1, min(max_columns_by_space, math.ceil(max(1, count) / rows)))
    while rows < max_rows_by_space and rows * columns < count:
        rows += 1
        columns = max(1, min(max_columns_by_space, math.ceil(max(1, count) / rows)))
    return rows, columns


def _rack_wall_indices(
    layout: dict[str, Any],
    count: int,
    class_index: int,
    dimensions: tuple[float, float, float],
) -> tuple[int, int]:
    columns = min(_rack_wall_capacity(layout, dimensions), max(1, count))
    return min(class_index, columns - 1), columns


def _rack_end_wall_indices(
    layout: dict[str, Any],
    count: int,
    class_index: int,
    dimensions: tuple[float, float, float],
) -> tuple[int, int]:
    columns = min(_rack_end_wall_capacity(layout, dimensions), max(1, count))
    return min(class_index, columns - 1), columns


def _rack_pattern(scenario: dict[str, Any]) -> str:
    if str(scenario.get("scenario_type")) == "nearly_empty":
        return "wall_left"
    value = (int(scenario["layout_index"]) * 3 + int(scenario["scenario_index"]) * 7 + 2) % 12
    if value < 8:
        return "parallel_rows"
    if value == 8:
        return "wall_left"
    if value == 9:
        return "wall_right"
    if value == 10:
        return "end_wall"
    return "end_cap_turn"


def _rack_end_cap_count(pattern: str, count: int) -> int:
    if pattern != "end_cap_turn" or count < 8:
        return 0
    return min(RACK_END_CAP_MAX_COUNT, max(1, count // 8))


def _rack_column_y(
    center: list[float],
    column_index: int,
    count: int,
    dimensions: tuple[float, float, float],
) -> float:
    if count <= 1:
        return float(center[1])
    spacing = float(dimensions[1]) + RACK_COLUMN_GAP_M
    return float(center[1]) + (column_index - (count - 1) * 0.5) * spacing


def _rack_column_x(
    center: list[float],
    column_index: int,
    count: int,
    dimensions: tuple[float, float, float],
) -> float:
    if count <= 1:
        return float(center[0])
    spacing = float(dimensions[1]) + RACK_COLUMN_GAP_M
    return float(center[0]) + (column_index - (count - 1) * 0.5) * spacing


def _use_rack_shelf(rng: random.Random, scenario: dict[str, Any], rack_anchors: list[dict[str, Any]]) -> bool:
    if not rack_anchors:
        return False
    probability = RACK_CONTENT_PROBABILITY.get(str(scenario["scenario_type"]), 0.65)
    return rng.random() < probability


def _sample_rack_content_pose(
    rng: random.Random,
    rack_anchors: list[dict[str, Any]],
    dimensions: tuple[float, float, float],
    class_index: int,
    scenario: dict[str, Any],
) -> tuple[list[float], str, str]:
    slot_budget = _rack_slot_budget(rack_anchors[0]["dimensions"], dimensions)
    rack_index = (class_index // max(1, slot_budget)) % len(rack_anchors)
    if str(scenario.get("scenario_type")) in {"cluttered_aisle", "rare_hazard"} and rng.random() < 0.20:
        rack_index = rng.randrange(len(rack_anchors))
    rack = rack_anchors[rack_index]
    rack_position = rack["position"]
    rack_dimensions = rack["dimensions"]
    local_x, local_y, shelf_z = _rack_content_slot(
        rack_dimensions,
        dimensions,
        class_index % max(1, slot_budget),
        rng,
    )
    yaw = math.radians(float(rack.get("rotation", [0.0, 0.0, 0.0])[2]))
    x = rack_position[0] + local_x * math.cos(yaw) - local_y * math.sin(yaw)
    y = rack_position[1] + local_x * math.sin(yaw) + local_y * math.cos(yaw)
    z = rack_position[2] + shelf_z + RACK_SHELF_THICKNESS_M * 0.5 + dimensions[2] * 0.5
    return [round(x, 3), round(y, 3), round(z, 3)], "rack_shelf", str(rack["id"])


def _rack_content_slot(
    rack_dimensions: tuple[float, float, float],
    object_dimensions: tuple[float, float, float],
    slot_index: int,
    rng: random.Random,
) -> tuple[float, float, float]:
    shelf_levels = _rack_shelf_levels(rack_dimensions[2])
    lanes_x = 2 if object_dimensions[0] <= rack_dimensions[0] * 0.42 else 1
    slots_y = _rack_slots_along_length(rack_dimensions, object_dimensions)
    level_index = slot_index % len(shelf_levels)
    level_slot = slot_index // len(shelf_levels)
    lane_x = level_slot % lanes_x
    lane_y = (level_slot // lanes_x) % slots_y

    if lanes_x == 1:
        local_x = 0.0
    else:
        local_x = (-0.24 if lane_x == 0 else 0.24) * rack_dimensions[0]
    if slots_y == 1:
        local_y = 0.0
    else:
        usable_length = rack_dimensions[1] * 0.76
        local_y = -usable_length * 0.5 + lane_y * (usable_length / (slots_y - 1))

    local_x += rng.uniform(-0.025, 0.025)
    local_y += rng.uniform(-0.04, 0.04)
    return local_x, local_y, shelf_levels[level_index]


def _rack_slot_budget(
    rack_dimensions: tuple[float, float, float],
    object_dimensions: tuple[float, float, float],
) -> int:
    lanes_x = 2 if object_dimensions[0] <= rack_dimensions[0] * 0.42 else 1
    return max(1, len(_rack_shelf_levels(rack_dimensions[2])) * lanes_x * _rack_slots_along_length(rack_dimensions, object_dimensions))


def _rack_slots_along_length(
    rack_dimensions: tuple[float, float, float],
    object_dimensions: tuple[float, float, float],
) -> int:
    slot_pitch = max(float(object_dimensions[1]) + 0.10, 0.45)
    return max(2, min(5, int(rack_dimensions[1] * 0.76 // slot_pitch) + 1))


def _rack_shelf_levels(rack_height: float) -> list[float]:
    if rack_height < 0.8:
        return [max(0.05, rack_height)]
    levels = [1.10, 2.60, 3.90]
    return [level for level in levels if level < rack_height - 0.10] or [max(0.05, rack_height * 0.75)]


def _use_pallet_grid(rng: random.Random, scenario: dict[str, Any]) -> bool:
    scenario_type = str(scenario.get("scenario_type"))
    if scenario_type in {"normal_operation", "busy_operation", "low_light"}:
        return rng.random() < 0.80
    return False


def _sample_pallet_grid_pose(
    rng: random.Random,
    layout: dict[str, Any],
    scenario: dict[str, Any],
    class_index: int,
    dimensions: tuple[float, float, float],
) -> tuple[list[float], list[float], str, str]:
    scenario_type = str(scenario.get("scenario_type"))
    zone_name = "loading_zone" if scenario_type == "busy_operation" and class_index % 3 else "storage_zone"
    zone = layout["spawn_zones"][zone_name]
    center = zone["center"]
    size = zone["size"]
    spacing_x = dimensions[0] + 0.35
    spacing_y = dimensions[1] + 0.25
    rows = max(1, min(3, int(float(size[0]) * 0.72 // spacing_x) + 1))
    columns = max(1, int(float(size[1]) * 0.78 // spacing_y) + 1)
    slot_count = max(1, rows * columns)
    slot_index = class_index % slot_count
    row_index = slot_index % rows
    column_index = slot_index // rows
    x = float(center[0]) + (row_index - (rows - 1) * 0.5) * spacing_x + rng.uniform(-0.04, 0.04)
    y = float(center[1]) + (column_index - (columns - 1) * 0.5) * spacing_y + rng.uniform(-0.04, 0.04)
    rotation = [0.0, 0.0, 0.0]
    x, y = _clamp_center_to_floor(layout, x, y, dimensions, rotation, margin=0.2)
    z = max(0.0, dimensions[2] * 0.5)
    return [round(x, 3), round(y, 3), round(z, 3)], rotation, zone_name, "pallet_grid"


def _sample_floor_position(
    rng: random.Random,
    layout: dict[str, Any],
    zone: dict[str, Any],
    dimensions: tuple[float, float, float],
    rotation: list[float],
    cluster_anchor: list[float] | None = None,
    cluster_radius: float = 1.25,
) -> tuple[list[float], str]:
    center = zone["center"]
    size = zone["size"]
    half_x, half_y, half_z = _rotated_half_extents(dimensions, rotation)
    min_x, max_x = _safe_axis_range(
        float(center[0]) - float(size[0]) * 0.5,
        float(center[0]) + float(size[0]) * 0.5,
        -float(layout["dimensions"]["width_m"]) * 0.5,
        float(layout["dimensions"]["width_m"]) * 0.5,
        half_x,
    )
    min_y, max_y = _safe_axis_range(
        float(center[1]) - float(size[1]) * 0.5,
        float(center[1]) + float(size[1]) * 0.5,
        -float(layout["dimensions"]["length_m"]) * 0.5,
        float(layout["dimensions"]["length_m"]) * 0.5,
        half_y,
    )
    if cluster_anchor is None:
        x = rng.uniform(min_x, max_x)
        y = rng.uniform(min_y, max_y)
    else:
        x = rng.uniform(cluster_anchor[0] - cluster_radius, cluster_anchor[0] + cluster_radius)
        y = rng.uniform(cluster_anchor[1] - cluster_radius, cluster_anchor[1] + cluster_radius)
        x = max(min_x, min(max_x, x))
        y = max(min_y, min(max_y, y))
    z = max(0.0, half_z)
    return [round(x, 3), round(y, 3), round(z, 3)], "floor"


def _sample_rotation(rng: random.Random, class_name: str, state: dict[str, Any]) -> list[float]:
    yaw = rng.uniform(-180.0, 180.0)
    pitch = 0.0
    roll = 0.0

    if state.get("fallen"):
        if rng.random() < 0.5:
            pitch = rng.choice([-90.0, 90.0]) + rng.uniform(-6.0, 6.0)
        else:
            roll = rng.choice([-90.0, 90.0]) + rng.uniform(-6.0, 6.0)
    elif state.get("tilted"):
        roll = rng.uniform(-12.0, 12.0)
        pitch = rng.uniform(-12.0, 12.0)

    return [round(pitch, 3), round(roll, 3), round(yaw, 3)]


def _safe_axis_range(zone_min: float, zone_max: float, floor_min: float, floor_max: float, half_extent: float) -> tuple[float, float]:
    margin = 0.05
    min_value = max(zone_min, floor_min + half_extent + margin)
    max_value = min(zone_max, floor_max - half_extent - margin)
    if min_value <= max_value:
        return min_value, max_value

    floor_safe_min = floor_min + half_extent + margin
    floor_safe_max = floor_max - half_extent - margin
    if floor_safe_min <= floor_safe_max:
        center = (zone_min + zone_max) * 0.5
        clamped = max(floor_safe_min, min(floor_safe_max, center))
        return clamped, clamped

    center = (floor_min + floor_max) * 0.5
    return center, center


def _clamp_center_to_floor(
    layout: dict[str, Any],
    x: float,
    y: float,
    dimensions: tuple[float, float, float],
    rotation: list[float],
    margin: float,
) -> tuple[float, float]:
    half_x, half_y, _half_z = _rotated_half_extents(dimensions, rotation)
    min_x = -float(layout["dimensions"]["width_m"]) * 0.5 + half_x + margin
    max_x = float(layout["dimensions"]["width_m"]) * 0.5 - half_x - margin
    min_y = -float(layout["dimensions"]["length_m"]) * 0.5 + half_y + margin
    max_y = float(layout["dimensions"]["length_m"]) * 0.5 - half_y - margin
    if min_x <= max_x:
        x = max(min_x, min(max_x, x))
    if min_y <= max_y:
        y = max(min_y, min(max_y, y))
    return x, y


def _rotated_half_extents(dimensions: tuple[float, float, float], rotation: list[float]) -> tuple[float, float, float]:
    hx, hy, hz = (float(dimensions[0]) * 0.5, float(dimensions[1]) * 0.5, float(dimensions[2]) * 0.5)
    rx, ry, rz = (math.radians(float(rotation[0])), math.radians(float(rotation[1])), math.radians(float(rotation[2])))
    cx, sx = math.cos(rx), math.sin(rx)
    cy, sy = math.cos(ry), math.sin(ry)
    cz, sz = math.cos(rz), math.sin(rz)

    r00 = cz * cy
    r01 = cz * sy * sx - sz * cx
    r02 = cz * sy * cx + sz * sx
    r10 = sz * cy
    r11 = sz * sy * sx + cz * cx
    r12 = sz * sy * cx - cz * sx
    r20 = -sy
    r21 = cy * sx
    r22 = cy * cx

    return (
        abs(r00) * hx + abs(r01) * hy + abs(r02) * hz,
        abs(r10) * hx + abs(r11) * hy + abs(r12) * hz,
        abs(r20) * hx + abs(r21) * hy + abs(r22) * hz,
    )


def _footprint(
    position: list[float],
    rotation: list[float],
    dimensions: tuple[float, float, float],
    padding: float,
) -> tuple[float, float, float, float]:
    half_x, half_y, _half_z = _rotated_half_extents(dimensions, rotation)
    x = float(position[0])
    y = float(position[1])
    return (
        x - half_x - padding,
        x + half_x + padding,
        y - half_y - padding,
        y + half_y + padding,
    )


def _overlaps_any(
    footprint: tuple[float, float, float, float],
    existing: list[tuple[float, float, float, float]],
) -> bool:
    return any(_footprints_overlap(footprint, other) for other in existing)


def _footprints_overlap(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> bool:
    return not (
        first[1] <= second[0]
        or first[0] >= second[1]
        or first[3] <= second[2]
        or first[2] >= second[3]
    )


def _sample_scale(
    rng: random.Random,
    class_name: str,
    randomization: str,
    asset: dict[str, Any] | None,
) -> list[float]:
    jitter = 0.04
    if randomization == "strong":
        jitter = 0.12
    elif randomization == "weak":
        jitter = 0.07

    if asset is not None:
        return [round(rng.uniform(1.0 - jitter, 1.0 + jitter), 3) for _ in range(3)]

    base = CLASS_DIMENSIONS[class_name]
    return [round(value * rng.uniform(1.0 - jitter, 1.0 + jitter), 3) for value in base]


def _object_dimensions(
    class_name: str,
    scale: list[float],
    asset: dict[str, Any] | None,
) -> tuple[float, float, float]:
    if class_name == "rack":
        base = CLASS_DIMENSIONS["rack"]
        if asset is None:
            return (float(scale[0]), float(scale[1]), float(scale[2]))
        bbox_size = asset.get("bbox_size") or base
        return (
            max(base[0], float(bbox_size[0]) * float(scale[0])),
            max(base[1], float(bbox_size[1]) * float(scale[1])),
            max(base[2], float(bbox_size[2]) * float(scale[2])),
        )

    if asset is None:
        return (float(scale[0]), float(scale[1]), float(scale[2]))

    bbox_size = asset.get("bbox_size") or CLASS_DIMENSIONS[class_name]
    return (
        max(0.05, float(bbox_size[0]) * float(scale[0])),
        max(0.05, float(bbox_size[1]) * float(scale[1])),
        max(0.05, float(bbox_size[2]) * float(scale[2])),
    )


def _sample_state(rng: random.Random, class_name: str, profile: dict[str, Any]) -> dict[str, Any]:
    states = profile["states"]
    fallen = class_name in {"box", "obstacle"} and rng.random() < float(states["fallen_ratio"])
    tilted = class_name in {"box", "obstacle"} and rng.random() < float(states["tilted_ratio"])
    aisle_blocking = class_name in {"pallet", "box", "obstacle"} and rng.random() < float(states["aisle_blockage"])
    return {
        "fallen": fallen,
        "tilted": tilted,
        "aisle_blocking": aisle_blocking,
    }
