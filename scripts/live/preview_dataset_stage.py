from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(globals().get("PROJECT_ROOT", Path(__file__).resolve().parents[2]))
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Preview a generated warehouse SDG stage in live Isaac Sim.")
    parser.add_argument("--manifest", default="C:/workspace/warehouse_dataset_generated/manifest.json")
    parser.add_argument("--scenario", default=None)
    parser.add_argument("--frame-id", default=None)
    parser.add_argument("--show-zones", action="store_true")
    parser.add_argument("--camera", default=None)
    return parser.parse_args()


def main() -> None:
    import omni.usd

    args = parse_args()
    manifest_path = Path(args.manifest)
    if not manifest_path.exists():
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    selection = _select_stage(manifest, args)
    stage_path = selection["stage_path"]

    context = omni.usd.get_context()
    context.open_stage(stage_path)
    stage = context.get_stage()
    if stage is None:
        raise RuntimeError(f"Could not open stage: {stage_path}")

    camera_path = args.camera or selection.get("camera_prim_path")
    if camera_path:
        _set_viewport_camera(camera_path)
        context.get_selection().set_selected_prim_paths([camera_path], True)
    if args.show_zones:
        _set_spawn_zones_visible(stage, True)

    status = {
        "stage_path": stage_path,
        "scenario_id": selection.get("scenario_id"),
        "frame_id": selection.get("frame_id"),
        "camera_prim_path": camera_path,
        "show_zones": bool(args.show_zones),
    }
    _write_status(status)
    print(f"Opened warehouse SDG stage: {stage_path}")
    print(json.dumps(status, indent=2))


def _select_stage(manifest: dict, args: argparse.Namespace) -> dict:
    if args.frame_id:
        matches = [item for item in manifest["frames"] if item["frame_id"] == args.frame_id]
        if not matches:
            raise ValueError(f"Frame not found in manifest: {args.frame_id}")
        frame = matches[0]
        return {
            "stage_path": frame["scenario_usd_path"],
            "scenario_id": frame["scenario_id"],
            "frame_id": frame["frame_id"],
            "camera_prim_path": frame["camera_prim_path"],
        }

    if args.scenario:
        matches = [item for item in manifest["scenarios"] if item["id"] == args.scenario]
        if not matches:
            raise ValueError(f"Scenario not found in manifest: {args.scenario}")
        scenario = matches[0]
        return {
            "stage_path": scenario.get("settled_usd_path") or scenario["usd_path"],
            "scenario_id": scenario["id"],
        }

    return {"stage_path": manifest["final_usd"]}


def _set_spawn_zones_visible(stage, visible: bool) -> None:
    from pxr import UsdGeom

    for prim in stage.Traverse():
        if "/SpawnZones/" not in str(prim.GetPath()):
            continue
        imageable = UsdGeom.Imageable(prim)
        if visible:
            imageable.MakeVisible()
        else:
            imageable.MakeInvisible()


def _set_viewport_camera(camera_path: str) -> None:
    try:
        from omni.kit.viewport.utility import get_active_viewport

        viewport = get_active_viewport()
        if viewport:
            viewport.camera_path = camera_path
    except Exception as exc:
        print(f"Could not set viewport camera: {exc}")


def _write_status(status: dict) -> None:
    status_dir = PROJECT_ROOT / ".sdg_live"
    status_dir.mkdir(parents=True, exist_ok=True)
    (status_dir / "status.txt").write_text(json.dumps(status, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
