from __future__ import annotations

import json
import math
import os
import random
from pathlib import Path
from typing import Any

PROXY_COLORS: dict[str, tuple[float, float, float]] = {
    "floor": (0.45, 0.45, 0.45),
    "wall": (0.70, 0.70, 0.68),
    "ceiling": (0.76, 0.76, 0.74),
    "light": (1.0, 0.92, 0.70),
    "rack": (0.25, 0.28, 0.30),
    "pallet": (0.55, 0.34, 0.15),
    "box": (0.73, 0.48, 0.22),
    "forklift": (0.95, 0.75, 0.10),
    "cone": (1.0, 0.28, 0.02),
    "sign": (0.1, 0.35, 1.0),
    "obstacle": (0.45, 0.45, 0.45),
    "worker": (0.15, 0.35, 0.95),
    "robot": (0.1, 0.65, 0.55),
}

CEILING_LIGHT_SPACING_M = 12.0
GENERATED_PANEL_SOURCE_SCALE = 0.25


def usd_asset_path(path: str | Path) -> str:
    return str(Path(path)).replace("\\", "/")


def relative_layer_path(from_file: Path, to_file: Path) -> str:
    rel = os.path.relpath(str(to_file), start=str(from_file.parent))
    return rel.replace("\\", "/")


class UsdDatasetBuilder:
    def __init__(
        self,
        config: dict[str, Any],
        output_root: Path,
        source_usds: list[Path],
        registry: dict[str, Any],
    ) -> None:
        self.config = config
        self.output_root = output_root
        self.source_usds = source_usds
        self.registry = registry
        self.usd_root = output_root / "usd"
        self.layout_root = self.usd_root / "layouts"
        self.scenario_root = self.usd_root / "scenarios"

    def build_base(self) -> Path:
        from pxr import Usd, UsdGeom

        self.usd_root.mkdir(parents=True, exist_ok=True)
        base_path = self.usd_root / "warehouse_base.usd"
        _remove_existing(base_path)
        stage = Usd.Stage.CreateNew(str(base_path))
        _set_stage_metadata(stage)

        world = UsdGeom.Xform.Define(stage, "/World")
        stage.SetDefaultPrim(world.GetPrim())

        library = UsdGeom.Scope.Define(stage, "/World/AssetLibrary")
        _set_sdg_data(library.GetPrim(), {"source_usds": [usd_asset_path(path) for path in self.source_usds]})
        for source_path in self.source_usds:
            prim_name = _safe_name(source_path.stem)
            source_prim = UsdGeom.Scope.Define(stage, f"/World/AssetLibrary/{prim_name}")
            _set_sdg_data(source_prim.GetPrim(), {"source_path": usd_asset_path(source_path)})

        root = UsdGeom.Scope.Define(stage, "/World/Generated")
        _set_sdg_data(root.GetPrim(), {"role": "generated_root"})

        stage.GetRootLayer().Save()
        return base_path

    def build_layout(self, base_path: Path, layout: dict[str, Any]) -> Path:
        from pxr import Usd, UsdGeom

        self.layout_root.mkdir(parents=True, exist_ok=True)
        layout_path = self.layout_root / f"{layout['id']}.usd"
        _remove_existing(layout_path)
        stage = Usd.Stage.CreateNew(str(layout_path))
        _set_stage_metadata(stage)
        stage.GetRootLayer().subLayerPaths.append(relative_layer_path(layout_path, base_path))
        _ensure_world_default(stage)

        layout_root = UsdGeom.Xform.Define(stage, f"/World/Generated/{layout['id']}")
        _set_sdg_data(layout_root.GetPrim(), layout)

        env = UsdGeom.Xform.Define(stage, "/World/Environment")
        _set_sdg_data(
            env.GetPrim(),
            {
                "layout_id": layout["id"],
                "environment_mode": "procedural_shell",
                "source_scene_catalog": layout.get("source_scene"),
                "source_scene_prim_path": layout.get("source_scene_prim_path", ""),
                "rack_fixed": False,
            },
        )
        self._build_procedural_shell(stage, "/World/Environment/Shell", layout)

        zones_root = UsdGeom.Scope.Define(stage, f"/World/Generated/{layout['id']}/SpawnZones")
        zones_root.GetPrim().SetCustomDataByKey("zone_names_json", json.dumps(list(layout["spawn_zones"].keys())))
        for zone_name, zone in layout["spawn_zones"].items():
            cube = UsdGeom.Cube.Define(stage, f"/World/Generated/{layout['id']}/SpawnZones/{zone_name}")
            cube.CreateSizeAttr(1.0)
            _set_xform(cube.GetPrim(), zone["center"], [0.0, 0.0, 0.0], zone["size"])
            _set_sdg_data(cube.GetPrim(), {"zone": zone_name, **zone})
            UsdGeom.Imageable(cube.GetPrim()).MakeInvisible()

        stage.GetRootLayer().Save()
        return layout_path

    def build_scenario(
        self,
        layout_path: Path,
        layout: dict[str, Any],
        scenario: dict[str, Any],
        objects: list[dict[str, Any]],
        frames: list[dict[str, Any]],
    ) -> Path:
        from pxr import Usd, UsdGeom, UsdLux

        layout_dir = self.scenario_root / layout["id"]
        layout_dir.mkdir(parents=True, exist_ok=True)
        scenario_path = layout_dir / f"{scenario['id']}.usd"
        _remove_existing(scenario_path)
        stage = Usd.Stage.CreateNew(str(scenario_path))
        _set_stage_metadata(stage)
        stage.GetRootLayer().subLayerPaths.append(relative_layer_path(scenario_path, layout_path))
        _ensure_world_default(stage)

        scenario_base = f"/World/Generated/{layout['id']}/Scenarios/{scenario['id']}"
        scenario_root = UsdGeom.Xform.Define(stage, scenario_base)
        _set_sdg_data(scenario_root.GetPrim(), scenario)

        objects_root = UsdGeom.Scope.Define(stage, f"{scenario_base}/Objects")
        objects_root.GetPrim().SetCustomDataByKey("count", len(objects))
        for obj in objects:
            self._define_object(stage, f"{scenario_base}/Objects/{obj['id']}", obj)

        lights_root = UsdGeom.Scope.Define(stage, f"{scenario_base}/Lights")
        lights_root.GetPrim().SetCustomDataByKey("lighting_count", len(scenario["lighting"]))
        for index, lighting in enumerate(scenario["lighting"]):
            group_path = f"{scenario_base}/Lights/{lighting['id']}"
            group = UsdGeom.Xform.Define(stage, group_path)
            _set_sdg_data(group.GetPrim(), lighting)
            if index != 0:
                UsdGeom.Imageable(group.GetPrim()).MakeInvisible()

            effective_intensity = _effective_light_intensity(lighting)
            dome = UsdLux.DomeLight.Define(stage, f"{group_path}/DomeLight")
            dome.CreateIntensityAttr(effective_intensity * GENERATED_PANEL_SOURCE_SCALE * 0.04)
            dome.CreateColorAttr(_kelvin_to_rgb(float(lighting["color_temperature_k"])))
            _define_scenario_soft_base_light(stage, group_path, layout, lighting)
            _define_scenario_ceiling_lights(stage, group_path, layout, lighting)

        cameras_root = UsdGeom.Scope.Define(stage, f"{scenario_base}/Cameras")
        cameras_root.GetPrim().SetCustomDataByKey("frame_count", len(frames))
        for frame in frames:
            self._define_camera(stage, f"{scenario_base}/Cameras/{frame['camera_id']}", frame)

        stage.GetRootLayer().Save()
        return scenario_path

    def build_final_stage(self, base_path: Path, preview_scenario_path: Path | None, manifest: dict[str, Any]) -> Path:
        from pxr import Usd, UsdGeom

        final_path = self.usd_root / "warehouse_dataset_stage.usd"
        _remove_existing(final_path)
        stage = Usd.Stage.CreateNew(str(final_path))
        _set_stage_metadata(stage)
        if preview_scenario_path is not None:
            stage.GetRootLayer().subLayerPaths.append(relative_layer_path(final_path, preview_scenario_path))
        else:
            stage.GetRootLayer().subLayerPaths.append(relative_layer_path(final_path, base_path))

        world = stage.GetPrimAtPath("/World")
        if not world:
            world = UsdGeom.Xform.Define(stage, "/World").GetPrim()
        stage.SetDefaultPrim(world)

        index = UsdGeom.Scope.Define(stage, "/World/DatasetIndex")
        _set_sdg_data(
            index.GetPrim(),
            {
                "dataset": manifest["dataset"],
                "layout_count": len(manifest["layouts"]),
                "scenario_count": len(manifest["scenarios"]),
                "frame_count": len(manifest["frames"]),
                "manifest_path": usd_asset_path(self.output_root / "manifest.json"),
                "source_usds": [usd_asset_path(path) for path in self.source_usds],
            },
        )

        stage.GetRootLayer().Save()
        return final_path

    def _build_procedural_shell(self, stage: Any, shell_path: str, layout: dict[str, Any]) -> None:
        from pxr import UsdGeom, UsdLux

        shell = UsdGeom.Xform.Define(stage, shell_path).GetPrim()
        dimensions = layout["dimensions"]
        width = float(dimensions["width_m"])
        length = float(dimensions["length_m"])
        ceiling_height = float(dimensions["ceiling_height_m"])
        _set_sdg_data(
            shell,
            {
                "role": "procedural_warehouse_shell",
                "layout_id": layout["id"],
                "dimensions": dimensions,
                "rules": [
                    "floor tiles form one contiguous grid",
                    "walls are placed only on floor perimeter",
                    "ceiling tiles cover the floor footprint",
                    "ceiling lights are attached to the ceiling grid",
                ],
            },
        )

        floor_asset = _pick_registry_asset(self.registry, "floor", layout["index"])
        wall_asset = _pick_straight_wall_asset(self.registry, layout["index"])
        ceiling_asset = _pick_registry_asset(self.registry, "ceiling", layout["index"])
        light_asset = _pick_registry_asset(self.registry, "light", layout["index"])

        floor_size = _asset_size(floor_asset, [6.0, 6.0, 0.05])
        tile_x = max(1.0, floor_size[0])
        tile_y = max(1.0, floor_size[1])
        floor_nx = max(1, math.ceil(width / tile_x))
        floor_ny = max(1, math.ceil(length / tile_y))
        floor_root = UsdGeom.Scope.Define(stage, f"{shell_path}/Floor").GetPrim()
        floor_root.SetCustomDataByKey("tile_count", floor_nx * floor_ny)
        for ix in range(floor_nx):
            for iy in range(floor_ny):
                position = [
                    (ix - (floor_nx - 1) * 0.5) * tile_x,
                    (iy - (floor_ny - 1) * 0.5) * tile_y,
                    0.0,
                ]
                self._define_asset_or_proxy(
                    stage,
                    f"{shell_path}/Floor/floor_{ix + 1:02d}_{iy + 1:02d}",
                    "floor",
                    floor_asset,
                    position,
                    [0.0, 0.0, 0.0],
                    [1.0, 1.0, 1.0],
                    [tile_x, tile_y, 0.05],
                )

        ceiling_size = _asset_size(ceiling_asset, [6.0, 6.0, 0.05])
        ceiling_tile_x = max(1.0, ceiling_size[0])
        ceiling_tile_y = max(1.0, ceiling_size[1])
        ceiling_nx = max(1, math.ceil(width / ceiling_tile_x))
        ceiling_ny = max(1, math.ceil(length / ceiling_tile_y))
        ceiling_root = UsdGeom.Scope.Define(stage, f"{shell_path}/Ceiling").GetPrim()
        ceiling_root.SetCustomDataByKey("tile_count", ceiling_nx * ceiling_ny)
        for ix in range(ceiling_nx):
            for iy in range(ceiling_ny):
                position = [
                    (ix - (ceiling_nx - 1) * 0.5) * ceiling_tile_x,
                    (iy - (ceiling_ny - 1) * 0.5) * ceiling_tile_y,
                    ceiling_height,
                ]
                self._define_asset_or_proxy(
                    stage,
                    f"{shell_path}/Ceiling/ceiling_{ix + 1:02d}_{iy + 1:02d}",
                    "ceiling",
                    ceiling_asset,
                    position,
                    [0.0, 0.0, 0.0],
                    [1.0, 1.0, 1.0],
                    [ceiling_tile_x, ceiling_tile_y, 0.05],
                )

        wall_size = _asset_size(wall_asset, [6.0, 0.2, 3.0])
        wall_length = max(1.0, wall_size[0])
        wall_height = max(2.0, ceiling_height)
        wall_root = UsdGeom.Scope.Define(stage, f"{shell_path}/Walls").GetPrim()
        wall_count = self._build_wall_run(
            stage,
            f"{shell_path}/Walls/front",
            "wall",
            wall_asset,
            length_axis="x",
            span=width,
            fixed_value=-length * 0.5,
            center_z=wall_height * 0.5,
            segment_length=wall_length,
            yaw=0.0,
            target_height=wall_height,
        )
        wall_count += self._build_wall_run(
            stage,
            f"{shell_path}/Walls/back",
            "wall",
            wall_asset,
            length_axis="x",
            span=width,
            fixed_value=length * 0.5,
            center_z=wall_height * 0.5,
            segment_length=wall_length,
            yaw=180.0,
            target_height=wall_height,
        )
        wall_count += self._build_wall_run(
            stage,
            f"{shell_path}/Walls/left",
            "wall",
            wall_asset,
            length_axis="y",
            span=length,
            fixed_value=-width * 0.5,
            center_z=wall_height * 0.5,
            segment_length=wall_length,
            yaw=90.0,
            target_height=wall_height,
        )
        wall_count += self._build_wall_run(
            stage,
            f"{shell_path}/Walls/right",
            "wall",
            wall_asset,
            length_axis="y",
            span=length,
            fixed_value=width * 0.5,
            center_z=wall_height * 0.5,
            segment_length=wall_length,
            yaw=-90.0,
            target_height=wall_height,
        )
        wall_root.SetCustomDataByKey("segment_count", wall_count)

        light_root = UsdGeom.Scope.Define(stage, f"{shell_path}/Lights").GetPrim()
        light_spacing = CEILING_LIGHT_SPACING_M
        light_nx = max(1, math.ceil(width / light_spacing))
        light_ny = max(1, math.ceil(length / light_spacing))
        light_root.SetCustomDataByKey("light_count", light_nx * light_ny)
        for ix in range(light_nx):
            for iy in range(light_ny):
                light_path = f"{shell_path}/Lights/light_{ix + 1:02d}_{iy + 1:02d}"
                position = [
                    (ix - (light_nx - 1) * 0.5) * light_spacing,
                    (iy - (light_ny - 1) * 0.5) * light_spacing,
                    ceiling_height - 0.2,
                ]
                if light_asset is not None:
                    self._define_asset_or_proxy(
                        stage,
                        light_path,
                        "light",
                        light_asset,
                        position,
                        [0.0, 0.0, 0.0],
                        [1.0, 1.0, 1.0],
                        [0.8, 2.0, 0.2],
                    )
                rect = UsdLux.RectLight.Define(stage, f"{light_path}/Emit")
                rect.CreateIntensityAttr(150.0)
                rect.CreateWidthAttr(2.0)
                rect.CreateHeightAttr(0.45)
                _set_xform(rect.GetPrim(), position, [0.0, 0.0, 0.0], [1.0, 1.0, 1.0])

    def _build_wall_run(
        self,
        stage: Any,
        prim_prefix: str,
        class_name: str,
        asset: dict[str, Any] | None,
        *,
        length_axis: str,
        span: float,
        fixed_value: float,
        center_z: float,
        segment_length: float,
        yaw: float,
        target_height: float,
    ) -> int:
        count = max(1, math.ceil(span / segment_length))
        asset_height = _asset_size(asset, [segment_length, 0.2, target_height])[2]
        z_scale = target_height / max(asset_height, 0.05)
        for index in range(count):
            variable = (index - (count - 1) * 0.5) * segment_length
            if length_axis == "x":
                position = [variable, fixed_value, center_z]
            else:
                position = [fixed_value, variable, center_z]
            self._define_asset_or_proxy(
                stage,
                f"{prim_prefix}_{index + 1:02d}",
                class_name,
                asset,
                position,
                [0.0, 0.0, yaw],
                [1.0, 1.0, z_scale],
                [segment_length, 0.2, center_z * 2.0],
            )
        return count

    def _define_object(self, stage: Any, prim_path: str, obj: dict[str, Any]) -> None:
        if obj["class"] == "rack":
            prim = self._define_rack_assembly(stage, prim_path, obj)
            _set_sdg_data(prim, obj)
            return

        asset = obj.get("asset")
        if asset:
            prim = self._define_asset_or_proxy(
                stage,
                prim_path,
                obj["class"],
                asset,
                obj["position"],
                obj["rotation"],
                obj["scale"],
                obj.get("dimensions", [1.0, 1.0, 1.0]),
            )
        else:
            prim = _define_proxy_object(stage, prim_path, obj)

        _set_sdg_data(prim, obj)

    def _define_rack_assembly(self, stage: Any, prim_path: str, obj: dict[str, Any]) -> Any:
        from pxr import UsdGeom

        root = UsdGeom.Xform.Define(stage, prim_path).GetPrim()
        _set_xform(root, obj["position"], obj["rotation"], [1.0, 1.0, 1.0])
        _apply_semantics(root, "rack")

        dimensions = [float(value) for value in obj.get("dimensions", [1.1, 4.0, 4.5])]
        shelf_asset = _rack_part_asset(self.registry, "shelf") or obj.get("asset")
        frame_asset = _rack_part_asset(self.registry, "frame") or obj.get("asset")

        shelf_levels = _rack_shelf_levels(dimensions[2])
        for index, shelf_z in enumerate(shelf_levels):
            self._define_asset_or_proxy(
                stage,
                f"{prim_path}/Shelf_{index + 1:02d}",
                "rack",
                shelf_asset,
                [0.0, 0.0, shelf_z],
                [0.0, 0.0, 0.0],
                _part_scale(shelf_asset, [dimensions[0], dimensions[1], 0.12]),
                [dimensions[0], dimensions[1], 0.12],
            )

        frame_positions = [
            [0.0, -dimensions[1] * 0.48, dimensions[2] * 0.5],
            [0.0, dimensions[1] * 0.48, dimensions[2] * 0.5],
        ]
        for index, position in enumerate(frame_positions):
            self._define_asset_or_proxy(
                stage,
                f"{prim_path}/Frame_{index + 1:02d}",
                "rack",
                frame_asset,
                position,
                [0.0, 0.0, 0.0],
                _part_scale(frame_asset, [dimensions[0], 0.12, dimensions[2]]),
                [dimensions[0], 0.12, dimensions[2]],
            )

        _set_sdg_data(
            root,
            {
                "class": "rack",
                "assembly": True,
                "shelf_count": len(shelf_levels),
                "frame_count": len(frame_positions),
                "source_shelf_asset": shelf_asset,
                "source_frame_asset": frame_asset,
            },
        )
        return root

    def _define_asset_or_proxy(
        self,
        stage: Any,
        prim_path: str,
        class_name: str,
        asset: dict[str, Any] | None,
        position: list[float],
        rotation: list[float],
        scale: list[float],
        proxy_size: list[float],
    ) -> Any:
        from pxr import UsdGeom

        if asset is None:
            return _define_basic_proxy(stage, prim_path, class_name, position, rotation, proxy_size)

        root = UsdGeom.Xform.Define(stage, prim_path).GetPrim()
        _set_xform(root, position, rotation, scale)
        _apply_semantics(root, class_name)

        offset = UsdGeom.Xform.Define(stage, f"{prim_path}/Offset").GetPrim()
        center = _asset_center(asset)
        _set_xform(offset, [-center[0], -center[1], -center[2]], [0.0, 0.0, 0.0], [1.0, 1.0, 1.0])

        source = UsdGeom.Xform.Define(stage, f"{prim_path}/Offset/Source").GetPrim()
        source.GetReferences().ClearReferences()
        source.GetReferences().AddReference(usd_asset_path(asset["asset_path"]), asset["prim_path"])
        _apply_semantics(source, class_name)
        _bind_class_material(stage, root, class_name)
        _bind_class_material(stage, source, class_name)
        _set_sdg_data(
            source,
            {
                "class": class_name,
                "source_asset": True,
                "asset_path": asset.get("asset_path"),
                "prim_path": asset.get("prim_path"),
                "bbox_center": asset.get("bbox_center"),
                "bbox_size": asset.get("bbox_size"),
            },
        )
        return root

    def _define_camera(self, stage: Any, prim_path: str, frame: dict[str, Any]) -> None:
        from pxr import Gf, Sdf, UsdGeom

        camera = UsdGeom.Camera.Define(stage, prim_path)
        _set_xform(camera.GetPrim(), frame["camera"]["position"], frame["camera"]["rotation"], [1.0, 1.0, 1.0])
        camera.CreateFocalLengthAttr(float(frame["camera"]["focal_length"]))
        camera.CreateFocusDistanceAttr(float(frame["camera"]["focus_distance"]))
        camera.CreateHorizontalApertureAttr(float(frame["camera"].get("horizontal_aperture_mm", 20.955)))
        camera.CreateVerticalApertureAttr(float(frame["camera"].get("vertical_aperture_mm", 11.787188)))
        _apply_camera_model(camera.GetPrim(), frame.get("camera", {}).get("model", {}), Sdf, Gf)
        _set_sdg_data(camera.GetPrim(), frame)


def _define_scenario_ceiling_lights(
    stage: Any,
    group_path: str,
    layout: dict[str, Any],
    lighting: dict[str, Any],
) -> None:
    from pxr import UsdGeom, UsdLux

    dimensions = layout["dimensions"]
    width = float(dimensions["width_m"])
    length = float(dimensions["length_m"])
    ceiling_height = float(dimensions["ceiling_height_m"])
    light_nx = max(1, math.ceil(width / CEILING_LIGHT_SPACING_M))
    light_ny = max(1, math.ceil(length / CEILING_LIGHT_SPACING_M))
    active_ratio = float(lighting.get("active_light_ratio", 1.0))
    base_intensity = _effective_light_intensity(lighting)
    color = _kelvin_to_rgb(float(lighting["color_temperature_k"]))
    seed = int(base_intensity * 1000.0) + sum(ord(char) for char in str(lighting.get("id", "")))

    panels = UsdGeom.Scope.Define(stage, f"{group_path}/CeilingPanels").GetPrim()
    panels.SetCustomDataByKey("light_count", light_nx * light_ny)
    panels.SetCustomDataByKey("active_light_ratio", round(active_ratio, 3))

    for ix in range(light_nx):
        for iy in range(light_ny):
            rng = random.Random(seed + ix * 92821 + iy * 68917)
            is_active = rng.random() <= active_ratio
            factor = rng.uniform(0.85, 1.15) if is_active else rng.uniform(0.08, 0.22)
            position = [
                (ix - (light_nx - 1) * 0.5) * CEILING_LIGHT_SPACING_M,
                (iy - (light_ny - 1) * 0.5) * CEILING_LIGHT_SPACING_M,
                ceiling_height - 0.25,
            ]
            rect = UsdLux.RectLight.Define(stage, f"{group_path}/CeilingPanels/panel_{ix + 1:02d}_{iy + 1:02d}")
            rect.CreateIntensityAttr(base_intensity * GENERATED_PANEL_SOURCE_SCALE * factor)
            rect.CreateColorAttr(color)
            rect.CreateWidthAttr(2.4)
            rect.CreateHeightAttr(0.7)
            _set_xform(rect.GetPrim(), position, [0.0, 0.0, 0.0], [1.0, 1.0, 1.0])


def _define_scenario_soft_base_light(
    stage: Any,
    group_path: str,
    layout: dict[str, Any],
    lighting: dict[str, Any],
) -> None:
    from pxr import UsdLux

    dimensions = layout["dimensions"]
    width = float(dimensions["width_m"])
    length = float(dimensions["length_m"])
    ceiling_height = float(dimensions["ceiling_height_m"])
    fill = UsdLux.RectLight.Define(stage, f"{group_path}/SoftBaseLight")
    fill.CreateIntensityAttr(_effective_light_intensity(lighting) * GENERATED_PANEL_SOURCE_SCALE * 0.06)
    fill.CreateColorAttr(_kelvin_to_rgb(float(lighting["color_temperature_k"])))
    fill.CreateWidthAttr(max(width * 0.95, CEILING_LIGHT_SPACING_M))
    fill.CreateHeightAttr(max(length * 0.95, CEILING_LIGHT_SPACING_M))
    _set_xform(fill.GetPrim(), [0.0, 0.0, ceiling_height - 0.45], [0.0, 0.0, 0.0], [1.0, 1.0, 1.0])
    _set_sdg_data(fill.GetPrim(), {"role": "source_relative_soft_base_light", "source_scale": GENERATED_PANEL_SOURCE_SCALE})


def _effective_light_intensity(lighting: dict[str, Any]) -> float:
    exposure_ev = float(lighting.get("exposure", 0.0))
    return float(lighting["intensity"]) * (2.0 ** exposure_ev)


def _set_xform(prim: Any, translate: list[float], rotate: list[float], scale: list[float]) -> None:
    from pxr import UsdGeom

    api = UsdGeom.XformCommonAPI(prim)
    api.SetTranslate(tuple(float(value) for value in translate))
    api.SetRotate(tuple(float(value) for value in rotate), UsdGeom.XformCommonAPI.RotationOrderXYZ)
    api.SetScale(tuple(float(value) for value in scale))


def _set_stage_metadata(stage: Any) -> None:
    from pxr import UsdGeom

    UsdGeom.SetStageUpAxis(stage, UsdGeom.Tokens.z)
    UsdGeom.SetStageMetersPerUnit(stage, 1.0)


def _ensure_world_default(stage: Any) -> None:
    from pxr import UsdGeom

    world = UsdGeom.Xform.Define(stage, "/World").GetPrim()
    stage.SetDefaultPrim(world)


def _pick_registry_asset(registry: dict[str, Any], class_name: str, index: int) -> dict[str, Any] | None:
    candidates = registry.get("classes", {}).get(class_name, [])
    if not candidates:
        return None
    return candidates[index % len(candidates)]


def _pick_straight_wall_asset(registry: dict[str, Any], index: int) -> dict[str, Any] | None:
    candidates = registry.get("classes", {}).get("wall", [])
    x_major = []
    x_major_with_thickness = []
    straight = []
    for asset in candidates:
        size = _asset_size(asset, [0.0, 0.0, 0.0])
        horizontal = sorted([size[0], size[1]])
        if horizontal[0] <= 0.35 and horizontal[1] >= 2.0 and size[2] >= 2.0:
            straight.append(asset)
        if size[0] >= 2.0 and size[1] <= 0.35 and size[2] >= 2.0:
            x_major.append(asset)
        if size[0] >= 2.0 and 0.05 <= size[1] <= 0.35 and size[2] >= 2.0:
            x_major_with_thickness.append(asset)
    if x_major_with_thickness:
        return x_major_with_thickness[index % len(x_major_with_thickness)]
    if x_major:
        return x_major[index % len(x_major)]
    if straight:
        return straight[index % len(straight)]
    return _pick_registry_asset(registry, "wall", index)


def _asset_size(asset: dict[str, Any] | None, fallback: list[float]) -> list[float]:
    if asset is None:
        return list(fallback)
    size = asset.get("bbox_size") or fallback
    result = [float(value) for value in size]
    return [result[0] or fallback[0], result[1] or fallback[1], result[2] or fallback[2]]


def _asset_center(asset: dict[str, Any]) -> list[float]:
    center = asset.get("bbox_center") or [0.0, 0.0, 0.0]
    return [float(value) for value in center]


def _rack_part_asset(registry: dict[str, Any], part_name: str) -> dict[str, Any] | None:
    for asset in registry.get("classes", {}).get("rack", []):
        name = str(asset.get("name", "")).lower()
        if part_name in name:
            return asset
    return None


def _part_scale(asset: dict[str, Any] | None, target_size: list[float]) -> list[float]:
    if asset is None:
        return [1.0, 1.0, 1.0]
    source_size = _asset_size(asset, target_size)
    return [
        round(float(target_size[index]) / max(float(source_size[index]), 0.05), 4)
        for index in range(3)
    ]


def _rack_shelf_levels(rack_height: float) -> list[float]:
    if rack_height <= 1.0:
        return [max(0.15, rack_height * 0.75)]
    levels = [1.10, 2.60, 3.90]
    return [level for level in levels if level < rack_height - 0.10] or [rack_height * 0.5]


def _define_basic_proxy(
    stage: Any,
    prim_path: str,
    class_name: str,
    position: list[float],
    rotation: list[float],
    scale: list[float],
) -> Any:
    from pxr import UsdGeom

    root = UsdGeom.Xform.Define(stage, prim_path).GetPrim()
    _set_xform(root, position, rotation, [1.0, 1.0, 1.0])
    _apply_semantics(root, class_name)

    geom = UsdGeom.Cube.Define(stage, f"{prim_path}/Geom")
    geom.CreateSizeAttr(1.0)
    _set_xform(geom.GetPrim(), [0.0, 0.0, 0.0], [0.0, 0.0, 0.0], scale)
    _apply_semantics(geom.GetPrim(), class_name)
    _set_display_color(geom, class_name)
    _set_sdg_data(geom.GetPrim(), {"class": class_name, "proxy_geom": True})
    _set_sdg_data(root, {"class": class_name, "proxy_root": True})
    return root


def _apply_semantics(prim: Any, class_name: str) -> None:
    prim.SetCustomDataByKey("semantic_class", class_name)
    try:
        from pxr import Semantics

        api = Semantics.SemanticsAPI.Apply(prim, "Semantics")
        api.CreateSemanticTypeAttr("class")
        api.CreateSemanticDataAttr(class_name)
    except Exception:
        return


def _apply_camera_model(prim: Any, model: dict[str, Any], sdf: Any, gf: Any) -> None:
    projection_type = str(model.get("projection_type", "pinhole"))
    _create_or_set_attr(prim, "cameraProjectionType", sdf.ValueTypeNames.Token, projection_type)
    distortion_model = str(model.get("distortion_model", "pinhole"))
    if distortion_model == "opencvFisheye":
        _create_or_set_attr(prim, "omni:lensdistortion:model", sdf.ValueTypeNames.Token, "opencvFisheye")
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:cx", sdf.ValueTypeNames.Float, float(model["cx"]))
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:cy", sdf.ValueTypeNames.Float, float(model["cy"]))
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:fx", sdf.ValueTypeNames.Float, float(model["fx"]))
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:fy", sdf.ValueTypeNames.Float, float(model["fy"]))
        _create_or_set_attr(
            prim,
            "omni:lensdistortion:opencvFisheye:imageSize",
            sdf.ValueTypeNames.Int2,
            gf.Vec2i(int(model["image_size"][0]), int(model["image_size"][1])),
        )
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:k1", sdf.ValueTypeNames.Float, float(model["k1"]))
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:k2", sdf.ValueTypeNames.Float, float(model["k2"]))
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:k3", sdf.ValueTypeNames.Float, float(model["k3"]))
        _create_or_set_attr(prim, "omni:lensdistortion:opencvFisheye:k4", sdf.ValueTypeNames.Float, float(model["k4"]))


def _create_or_set_attr(prim: Any, name: str, value_type: Any, value: Any) -> None:
    attr = prim.GetAttribute(name)
    if not attr:
        attr = prim.CreateAttribute(name, value_type, False)
    attr.Set(value)


def _define_proxy_object(stage: Any, prim_path: str, obj: dict[str, Any]) -> Any:
    from pxr import UsdGeom

    class_name = obj["class"]
    root = UsdGeom.Xform.Define(stage, prim_path).GetPrim()
    _set_xform(root, obj["position"], obj["rotation"], obj["scale"])
    _apply_semantics(root, class_name)

    geom_path = f"{prim_path}/Geom"
    if class_name == "cone":
        geom = UsdGeom.Cone.Define(stage, geom_path)
        geom.CreateHeightAttr(1.0)
        geom.CreateRadiusAttr(0.5)
    elif class_name in {"worker", "robot"}:
        geom = UsdGeom.Cylinder.Define(stage, geom_path)
        geom.CreateHeightAttr(1.0)
        geom.CreateRadiusAttr(0.5)
    else:
        geom = UsdGeom.Cube.Define(stage, geom_path)
        geom.CreateSizeAttr(1.0)

    geom_prim = geom.GetPrim()
    _apply_semantics(geom_prim, class_name)
    _set_display_color(geom, class_name)
    _set_sdg_data(geom_prim, {"class": class_name, "proxy_geom": True})

    if class_name == "forklift":
        _add_proxy_part(stage, prim_path, "Mast", "cube", [0.0, 0.35, 0.35], [0.18, 0.08, 0.75], class_name)
        _add_proxy_part(stage, prim_path, "Forks", "cube", [0.0, 0.65, -0.25], [0.75, 0.12, 0.08], class_name)
    elif class_name == "pallet":
        _add_proxy_part(stage, prim_path, "SlatA", "cube", [0.0, -0.28, 0.25], [1.0, 0.12, 0.10], class_name)
        _add_proxy_part(stage, prim_path, "SlatB", "cube", [0.0, 0.28, 0.25], [1.0, 0.12, 0.10], class_name)
    elif class_name == "sign":
        _add_proxy_part(stage, prim_path, "Pole", "cylinder", [0.0, 0.0, -0.45], [0.08, 0.08, 0.8], class_name)

    return root


def _add_proxy_part(
    stage: Any,
    root_path: str,
    name: str,
    shape: str,
    translate: list[float],
    scale: list[float],
    class_name: str,
) -> None:
    from pxr import UsdGeom

    part_path = f"{root_path}/{name}"
    if shape == "cylinder":
        geom = UsdGeom.Cylinder.Define(stage, part_path)
        geom.CreateHeightAttr(1.0)
        geom.CreateRadiusAttr(0.5)
    else:
        geom = UsdGeom.Cube.Define(stage, part_path)
        geom.CreateSizeAttr(1.0)
    _set_xform(geom.GetPrim(), translate, [0.0, 0.0, 0.0], scale)
    _apply_semantics(geom.GetPrim(), class_name)
    _set_display_color(geom, class_name)


def _set_display_color(geom: Any, class_name: str) -> None:
    color = PROXY_COLORS.get(class_name, (0.8, 0.8, 0.8))
    try:
        geom.CreateDisplayColorAttr([color])
    except Exception:
        return


def _bind_class_material(stage: Any, prim: Any, class_name: str) -> None:
    try:
        from pxr import Gf, Sdf, UsdShade

        color = PROXY_COLORS.get(class_name, (0.8, 0.8, 0.8))
        material_path = f"/World/Looks/{_safe_name(class_name)}_material"
        shader_path = f"{material_path}/PreviewSurface"
        material = UsdShade.Material.Define(stage, material_path)
        shader = UsdShade.Shader.Define(stage, shader_path)
        shader.CreateIdAttr("UsdPreviewSurface")
        shader.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).Set(Gf.Vec3f(*color))
        shader.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(0.55)
        material.CreateSurfaceOutput().ConnectToSource(shader.ConnectableAPI(), "surface")
        UsdShade.MaterialBindingAPI.Apply(prim).Bind(material)
    except Exception:
        return


def _set_sdg_data(prim: Any, value: Any) -> None:
    prim.SetCustomDataByKey("warehouse_sdg_json", json.dumps(_json_safe(value), ensure_ascii=False))


def _safe_name(value: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in value)
    if safe and safe[0].isdigit():
        safe = "_" + safe
    return safe or "unnamed"


def _remove_existing(path: Path) -> None:
    if path.exists():
        path.unlink()


def _json_safe(value: Any) -> Any:
    return json.loads(json.dumps(value, default=str))


def _kelvin_to_rgb(kelvin: float) -> tuple[float, float, float]:
    temp = max(1000.0, min(40000.0, kelvin)) / 100.0
    if temp <= 66.0:
        red = 255.0
        green = 99.4708025861 * __import__("math").log(temp) - 161.1195681661
        blue = 0.0 if temp <= 19.0 else 138.5177312231 * __import__("math").log(temp - 10.0) - 305.0447927307
    else:
        red = 329.698727446 * ((temp - 60.0) ** -0.1332047592)
        green = 288.1221695283 * ((temp - 60.0) ** -0.0755148492)
        blue = 255.0

    return (
        max(0.0, min(1.0, red / 255.0)),
        max(0.0, min(1.0, green / 255.0)),
        max(0.0, min(1.0, blue / 255.0)),
    )
