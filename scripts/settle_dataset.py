from __future__ import annotations

import argparse
import json
import sys
import traceback
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply physics schemas and settle generated proxy objects.")
    parser.add_argument("--config", default="configs/dataset_smoke.yaml")
    parser.add_argument("--max-scenarios", type=int, default=None)
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    from isaacsim import SimulationApp

    simulation_app = SimulationApp({"headless": True})
    exit_code = 0
    try:
        from warehouse_sdg.config import load_config, output_root
        from warehouse_sdg.source_audit import load_source_audit, source_audit_blocks

        config = load_config(PROJECT_ROOT / args.config)
        out_root = output_root(config)
        source_audit_path = out_root / "metadata" / "source_audit.json"
        if source_audit_path.exists():
            source_audit = load_source_audit(source_audit_path)
            if source_audit_blocks(config, source_audit):
                raise RuntimeError(f"Source asset audit blocks settle: {source_audit_path}")
        manifest_path = out_root / "manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(f"Manifest not found: {manifest_path}")

        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        report = _settle_manifest(config, manifest, args.max_scenarios, simulation_app)
        _write_manifest(out_root, manifest)

        report_path = out_root / "metadata" / "settle_report.json"
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({"settled": report["settled"], "failed": report["failed"], "report": str(report_path)}, indent=2), flush=True)
    except Exception:
        exit_code = 1
        traceback.print_exc()
    finally:
        simulation_app.close()
    if exit_code:
        raise SystemExit(exit_code)


def _settle_manifest(config: dict, manifest: dict, max_scenarios: int | None, simulation_app) -> dict:
    import omni.timeline
    import omni.usd

    physics_config = config.get("physics", {})
    enabled = bool(physics_config.get("enabled", True))
    dynamic_classes = set(physics_config.get("dynamic_classes", ["box", "pallet", "obstacle"]))
    fps = int(physics_config.get("fps", 60))
    settle_seconds = float(physics_config.get("settle_seconds", 2.0))
    steps = max(1, int(round(fps * settle_seconds)))
    selected = manifest.get("scenarios", [])
    if max_scenarios is not None:
        selected = selected[: max(0, int(max_scenarios))]

    report = {
        "enabled": enabled,
        "dynamic_classes": sorted(dynamic_classes),
        "settle_seconds": settle_seconds,
        "fps": fps,
        "settled": 0,
        "failed": 0,
        "scenarios": [],
    }
    if not enabled:
        for scenario in selected:
            scenario["settle_status"] = "skipped"
        return report

    context = omni.usd.get_context()
    timeline = omni.timeline.get_timeline_interface()
    layouts = {layout["id"]: layout for layout in manifest.get("layouts", [])}

    for scenario in selected:
        source_path = Path(scenario.get("original_usd_path") or scenario["usd_path"])
        settled_path = source_path.with_name(f"{source_path.stem}_settled.usd")
        scenario_report = {
            "scenario_id": scenario["id"],
            "source_usd_path": str(source_path),
            "settled_usd_path": str(settled_path),
            "status": "pending",
            "dynamic_objects": 0,
        }
        try:
            context.open_stage(str(source_path))
            stage = context.get_stage()
            if stage is None:
                raise RuntimeError(f"could not open stage: {source_path}")
            layout = layouts[scenario["layout_id"]]
            objects = _read_json(Path(scenario["object_metadata_path"]), default=[])
            _define_physics_scene(stage, scenario)
            _define_floor_collider(stage, scenario, layout)
            dynamic_count = 0
            for obj in objects:
                prim = stage.GetPrimAtPath(obj["prim_path"])
                if not prim or not prim.IsValid():
                    continue
                _add_colliders(prim)
                if obj.get("class") in dynamic_classes:
                    _add_rigid_body(prim)
                    dynamic_count += 1

            timeline.set_start_time(0)
            timeline.set_end_time(max(settle_seconds, 1.0))
            timeline.set_looping(False)
            timeline.play()
            for _ in range(steps):
                simulation_app.update()
            timeline.pause()

            stage.GetRootLayer().Export(str(settled_path))
            scenario["original_usd_path"] = scenario.get("original_usd_path") or scenario["usd_path"]
            scenario["settled_usd_path"] = str(settled_path).replace("\\", "/")
            scenario["usd_path"] = scenario["settled_usd_path"]
            scenario["settle_status"] = "completed"
            _update_frame_stage_paths(manifest, scenario)
            scenario_report["status"] = "completed"
            scenario_report["dynamic_objects"] = dynamic_count
            report["settled"] += 1
        except Exception as exc:
            scenario["settle_status"] = "failed"
            scenario["settle_error"] = str(exc)
            scenario_report["status"] = "failed"
            scenario_report["error"] = str(exc)
            report["failed"] += 1
        report["scenarios"].append(scenario_report)

    return report


def _define_physics_scene(stage, scenario: dict) -> None:
    from pxr import Sdf, UsdPhysics

    path = Sdf.Path(f"/World/Generated/{scenario['layout_id']}/Scenarios/{scenario['id']}/PhysicsScene")
    UsdPhysics.Scene.Define(stage, path)


def _define_floor_collider(stage, scenario: dict, layout: dict) -> None:
    from pxr import UsdGeom

    dimensions = layout["dimensions"]
    path = f"/World/Generated/{scenario['layout_id']}/Scenarios/{scenario['id']}/Physics/FloorCollider"
    floor = UsdGeom.Cube.Define(stage, path)
    floor.CreateSizeAttr(1.0)
    _set_xform(
        floor.GetPrim(),
        [0.0, 0.0, -0.05],
        [0.0, 0.0, 0.0],
        [float(dimensions["width_m"]), float(dimensions["length_m"]), 0.1],
    )
    UsdGeom.Imageable(floor.GetPrim()).MakeInvisible()
    _add_colliders(floor.GetPrim())


def _add_colliders(root_prim) -> None:
    from pxr import PhysxSchema, Usd, UsdGeom, UsdPhysics

    for prim in Usd.PrimRange(root_prim):
        if prim.IsA(UsdGeom.Gprim):
            if not prim.HasAPI(UsdPhysics.CollisionAPI):
                collision_api = UsdPhysics.CollisionAPI.Apply(prim)
            else:
                collision_api = UsdPhysics.CollisionAPI(prim)
            collision_api.CreateCollisionEnabledAttr(True)
            if not prim.HasAPI(PhysxSchema.PhysxCollisionAPI):
                physx_collision_api = PhysxSchema.PhysxCollisionAPI.Apply(prim)
            else:
                physx_collision_api = PhysxSchema.PhysxCollisionAPI(prim)
            physx_collision_api.CreateContactOffsetAttr(0.001)
            physx_collision_api.CreateRestOffsetAttr(0.0)


def _add_rigid_body(prim) -> None:
    from pxr import PhysxSchema, UsdPhysics

    if not prim.HasAPI(UsdPhysics.RigidBodyAPI):
        rigid_body_api = UsdPhysics.RigidBodyAPI.Apply(prim)
    else:
        rigid_body_api = UsdPhysics.RigidBodyAPI(prim)
    rigid_body_api.CreateRigidBodyEnabledAttr(True)
    if not prim.HasAPI(PhysxSchema.PhysxRigidBodyAPI):
        physx_rigid_body_api = PhysxSchema.PhysxRigidBodyAPI.Apply(prim)
    else:
        physx_rigid_body_api = PhysxSchema.PhysxRigidBodyAPI(prim)
    disable_gravity_attr = physx_rigid_body_api.GetDisableGravityAttr()
    if disable_gravity_attr:
        disable_gravity_attr.Set(False)
    physx_rigid_body_api.CreateAngularDampingAttr(0.1)


def _set_xform(prim, translate: list[float], rotate: list[float], scale: list[float]) -> None:
    from pxr import UsdGeom

    api = UsdGeom.XformCommonAPI(prim)
    api.SetTranslate(tuple(float(value) for value in translate))
    api.SetRotate(tuple(float(value) for value in rotate), UsdGeom.XformCommonAPI.RotationOrderXYZ)
    api.SetScale(tuple(float(value) for value in scale))


def _update_frame_stage_paths(manifest: dict, scenario: dict) -> None:
    for frame in manifest.get("frames", []):
        if frame.get("scenario_id") != scenario["id"]:
            continue
        frame["original_scenario_usd_path"] = frame.get("original_scenario_usd_path") or frame["scenario_usd_path"]
        frame["scenario_usd_path"] = scenario["settled_usd_path"]


def _write_manifest(out_root: Path, manifest: dict) -> None:
    manifest_path = out_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    frames_path = out_root / "frames.jsonl"
    with frames_path.open("w", encoding="utf-8") as handle:
        for frame in manifest.get("frames", []):
            handle.write(json.dumps(frame, ensure_ascii=False) + "\n")


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default


if __name__ == "__main__":
    main()
