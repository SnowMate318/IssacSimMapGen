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
    parser = argparse.ArgumentParser(description="Capture warehouse SDG frames with Replicator.")
    parser.add_argument("--config", default="configs/dataset_smoke.yaml")
    parser.add_argument("--max-frames", type=int, default=20)
    parser.add_argument("--metadata-only", action="store_true")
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
        capture_root = out_root / "captures" / Path(args.config).stem
        capture_root.mkdir(parents=True, exist_ok=True)
        source_audit_path = out_root / "metadata" / "source_audit.json"
        if source_audit_path.exists():
            source_audit = load_source_audit(source_audit_path)
            if source_audit_blocks(config, source_audit):
                _write_capture_report(
                    capture_root,
                    {
                        "mode": "preflight_failed",
                        "reason": "source_audit_invalid",
                        "source_audit": str(source_audit_path),
                        "errors": source_audit.get("errors", []),
                    },
                )
                raise RuntimeError(f"Source asset audit blocks capture: {source_audit_path}")

        manifest_path = out_root / "manifest.json"
        if not manifest_path.exists():
            raise FileNotFoundError(
                f"Manifest not found: {manifest_path}. Run scripts/build_dataset_usd.py first."
            )

        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        frames = manifest["frames"][: max(0, int(args.max_frames))]

        if args.metadata_only:
            _write_capture_plan(capture_root, frames)
            _write_capture_report(
                capture_root,
                {
                    "mode": "metadata_only",
                    "frames_requested": len(frames),
                    "frames": [],
                    "normals_requested": bool(config.get("capture", {}).get("outputs", {}).get("normals", False)),
                    "normals_supported": None,
                },
            )
            print(
                json.dumps({"mode": "metadata_only", "frames": len(frames), "output": str(capture_root)}, indent=2),
                flush=True,
            )
            return

        _capture_with_replicator(config, capture_root, frames)
        print(json.dumps({"mode": "replicator", "frames": len(frames), "output": str(capture_root)}, indent=2), flush=True)
    except Exception:
        exit_code = 1
        traceback.print_exc()
    finally:
        simulation_app.close()
    if exit_code:
        raise SystemExit(exit_code)


def _capture_with_replicator(config: dict, capture_root: Path, frames: list[dict]) -> None:
    import omni.replicator.core as rep
    import omni.usd
    from pxr import UsdGeom

    outputs = config.get("capture", {}).get("outputs", {})
    normals_requested = bool(outputs.get("normals", False))
    normals_supported = normals_requested
    writer_kwargs = {
        "rgb": bool(outputs.get("rgb", True)),
        "distance_to_camera": bool(outputs.get("depth", True)),
        "semantic_segmentation": bool(outputs.get("semantic", True)),
        "instance_segmentation": bool(outputs.get("instance", True)),
        "bounding_box_2d_tight": bool(outputs.get("bbox_2d", True)),
        "bounding_box_3d": bool(outputs.get("bbox_3d", True)),
        "normals": normals_requested,
    }

    context = omni.usd.get_context()
    current_stage_path = None
    metadata_rows = []
    report: dict = {
        "mode": "replicator",
        "frames_requested": len(frames),
        "frames": [],
        "normals_requested": normals_requested,
        "normals_supported": normals_supported,
    }

    for frame_index, frame in enumerate(frames):
        stage_path = frame["scenario_usd_path"]
        if stage_path != current_stage_path:
            context.open_stage(stage_path)
            current_stage_path = stage_path

        stage = context.get_stage()
        if stage is None:
            raise RuntimeError(f"Could not open stage for frame {frame['frame_id']}: {stage_path}")

        _select_lighting(stage, frame["lighting_prim_path"])
        camera_prim = stage.GetPrimAtPath(frame["camera_prim_path"])
        if not camera_prim or not camera_prim.IsValid():
            raise RuntimeError(f"Missing camera prim: {frame['camera_prim_path']}")

        imageable = UsdGeom.Imageable(camera_prim)
        if not imageable:
            raise RuntimeError(f"Camera prim is not imageable: {frame['camera_prim_path']}")

        camera_metadata = _camera_metadata(camera_prim, frame["resolution"])
        frame_dir = capture_root / frame["split"] / frame["frame_id"]
        frame_dir.mkdir(parents=True, exist_ok=True)

        render_product = rep.create.render_product(
            frame["camera_prim_path"],
            tuple(int(v) for v in frame["resolution"]),
        )
        writer = rep.WriterRegistry.get("BasicWriter")
        active_writer_kwargs = dict(writer_kwargs)
        active_writer_kwargs["normals"] = normals_supported
        try:
            writer.initialize(output_dir=str(frame_dir), **active_writer_kwargs)
        except Exception as exc:
            if not normals_supported:
                raise
            normals_supported = False
            report["normals_supported"] = False
            report["normals_error"] = str(exc)
            active_writer_kwargs["normals"] = False
            writer.initialize(output_dir=str(frame_dir), **active_writer_kwargs)
        writer.attach([render_product])
        rep.orchestrator.step()
        writer.detach()
        rep.orchestrator.wait_until_complete()

        try:
            render_product.destroy()
        except Exception:
            pass

        validation = _validate_capture_outputs(frame_dir, outputs, normals_supported)
        metadata = dict(frame)
        metadata["capture_index"] = frame_index
        metadata["output_dir"] = str(frame_dir)
        metadata["camera_parameters"] = camera_metadata
        metadata["active_lighting_prim_path"] = frame["lighting_prim_path"]
        metadata["validation"] = validation
        (frame_dir / "metadata.json").write_text(json.dumps(metadata, indent=2), encoding="utf-8")
        metadata_rows.append(metadata)
        report["frames"].append(
            {
                "frame_id": frame["frame_id"],
                "output_dir": str(frame_dir),
                "valid": validation["valid"],
                "reasons": validation["reasons"],
            }
        )

    _write_capture_plan(capture_root, metadata_rows)
    _write_capture_report(capture_root, report)


def _select_lighting(stage, active_lighting_path: str) -> None:
    from pxr import UsdGeom

    scenario_root = "/".join(active_lighting_path.split("/")[:-2])
    lights_root = f"{scenario_root}/Lights"
    root_prim = stage.GetPrimAtPath(lights_root)
    if not root_prim:
        return

    for child in root_prim.GetChildren():
        imageable = UsdGeom.Imageable(child)
        if str(child.GetPath()) == active_lighting_path:
            imageable.MakeVisible()
        else:
            imageable.MakeInvisible()


def _write_capture_plan(capture_root: Path, frames: list[dict]) -> None:
    capture_root.mkdir(parents=True, exist_ok=True)
    (capture_root / "capture_plan.json").write_text(json.dumps(frames, indent=2), encoding="utf-8")


def _write_capture_report(capture_root: Path, report: dict) -> None:
    capture_root.mkdir(parents=True, exist_ok=True)
    (capture_root / "capture_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")


def _camera_metadata(camera_prim, resolution: list[int]) -> dict:
    from pxr import Usd, UsdGeom

    camera = UsdGeom.Camera(camera_prim)
    focal_length = float(camera.GetFocalLengthAttr().Get() or 0.0)
    horizontal_aperture = float(camera.GetHorizontalApertureAttr().Get() or 20.955)
    vertical_aperture = float(camera.GetVerticalApertureAttr().Get() or 0.0)
    width = int(resolution[0])
    height = int(resolution[1])
    if vertical_aperture <= 0.0 and width > 0:
        vertical_aperture = horizontal_aperture * height / width
    fx = focal_length / horizontal_aperture * width if horizontal_aperture else 0.0
    fy = focal_length / vertical_aperture * height if vertical_aperture else 0.0
    matrix = UsdGeom.Xformable(camera_prim).ComputeLocalToWorldTransform(Usd.TimeCode.Default())
    projection_type = camera_prim.GetAttribute("cameraProjectionType").Get() or "pinhole"
    distortion_model = camera_prim.GetAttribute("omni:lensdistortion:model").Get() or "pinhole"

    intrinsics = {
        "fx": round(fx, 6),
        "fy": round(fy, 6),
        "cx": round(width * 0.5, 6),
        "cy": round(height * 0.5, 6),
        "width": width,
        "height": height,
    }
    distortion = None
    if distortion_model == "opencvFisheye":
        image_size = camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:imageSize").Get() or (width, height)
        intrinsics = {
            "fx": round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:fx").Get() or fx), 6),
            "fy": round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:fy").Get() or fy), 6),
            "cx": round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:cx").Get() or (width * 0.5)), 6),
            "cy": round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:cy").Get() or (height * 0.5)), 6),
            "width": int(image_size[0]),
            "height": int(image_size[1]),
        }
        distortion = {
            "model": distortion_model,
            "k": [
                round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:k1").Get() or 0.0), 6),
                round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:k2").Get() or 0.0), 6),
                round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:k3").Get() or 0.0), 6),
                round(float(camera_prim.GetAttribute("omni:lensdistortion:opencvFisheye:k4").Get() or 0.0), 6),
            ],
        }

    return {
        "projection_type": str(projection_type),
        "distortion_model": str(distortion_model),
        "focal_length_mm": round(focal_length, 6),
        "horizontal_aperture_mm": round(horizontal_aperture, 6),
        "vertical_aperture_mm": round(vertical_aperture, 6),
        "intrinsics": intrinsics,
        "distortion": distortion,
        "camera_to_world": [[float(matrix[row][col]) for col in range(4)] for row in range(4)],
    }


def _validate_capture_outputs(frame_dir: Path, outputs: dict, normals_supported: bool) -> dict:
    reasons: list[str] = []
    files = {
        "rgb": _has_file(frame_dir, "rgb_*.png"),
        "depth": _has_file(frame_dir, "distance_to_camera_*.npy"),
        "semantic": _has_file(frame_dir, "semantic_segmentation_*.png"),
        "instance": _has_file(frame_dir, "instance_segmentation_*.png"),
        "bbox_2d": _has_file(frame_dir, "bounding_box_2d_tight_*.npy"),
        "bbox_3d": _has_file(frame_dir, "bounding_box_3d_*.npy"),
        "normals": _has_file(frame_dir, "normals_*.npy") or _has_file(frame_dir, "normals_*.png"),
    }

    for key, expected in (
        ("rgb", bool(outputs.get("rgb", True))),
        ("depth", bool(outputs.get("depth", True))),
        ("semantic", bool(outputs.get("semantic", True))),
        ("instance", bool(outputs.get("instance", True))),
        ("bbox_2d", bool(outputs.get("bbox_2d", True))),
        ("bbox_3d", bool(outputs.get("bbox_3d", True))),
    ):
        if expected and not files[key]:
            reasons.append(f"missing_{key}")

    if bool(outputs.get("normals", False)) and normals_supported and not files["normals"]:
        reasons.append("missing_normals")

    invalid_depth_ratio = _invalid_depth_ratio(frame_dir)
    if invalid_depth_ratio is not None and invalid_depth_ratio > 0.01:
        reasons.append(f"invalid_depth_ratio:{invalid_depth_ratio:.6f}")

    return {
        "valid": len(reasons) == 0,
        "reasons": reasons,
        "files": files,
        "invalid_depth_ratio": invalid_depth_ratio,
    }


def _has_file(frame_dir: Path, pattern: str) -> bool:
    return any(path.is_file() and path.stat().st_size > 0 for path in frame_dir.glob(pattern))


def _invalid_depth_ratio(frame_dir: Path) -> float | None:
    depth_files = list(frame_dir.glob("distance_to_camera_*.npy"))
    if not depth_files:
        return None
    try:
        import numpy as np

        depth = np.load(depth_files[0])
        if depth.size == 0:
            return 1.0
        invalid = ~np.isfinite(depth)
        return float(invalid.sum()) / float(depth.size)
    except Exception:
        return None


if __name__ == "__main__":
    main()
