from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def validate_source_usds(source_usds: list[Path]) -> list[str]:
    errors: list[str] = []
    for usd_path in source_usds:
        if not usd_path.exists():
            errors.append(f"missing source USD: {usd_path}")
    return errors


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if not manifest.get("layouts"):
        errors.append("manifest has no layouts")
    if not manifest.get("scenarios"):
        errors.append("manifest has no scenarios")
    if not manifest.get("frames"):
        errors.append("manifest has no frames")
    if not manifest.get("source_audit"):
        errors.append("manifest has no source_audit report")

    for frame in manifest.get("frames", []):
        camera = frame.get("camera", {})
        position = camera.get("position", [0, 0, 0])
        if len(position) != 3:
            errors.append(f"invalid camera position in {frame.get('frame_id')}")
        elif float(position[2]) <= 0.05:
            errors.append(f"camera too low in {frame.get('frame_id')}")
        if frame.get("split") == "unassigned":
            errors.append(f"frame has unassigned split: {frame.get('frame_id')}")

    return errors


def build_dataset_validation_report(config: dict[str, Any], manifest: dict[str, Any], out_root: Path) -> dict[str, Any]:
    report = {
        "valid": True,
        "errors": [],
        "warnings": [],
        "checks": {},
    }

    _extend(report, validate_manifest(manifest), severity="errors")
    _check_source_audit(report, manifest)
    _check_missing_assets(report, manifest)
    _check_object_metadata(report, manifest)
    _check_stage_semantics(report, config, manifest)
    _check_capture_outputs(report, config, out_root)
    report["valid"] = not report["errors"]
    return report


def validate_stage_file(path: Path) -> list[str]:
    from pxr import Usd

    errors: list[str] = []
    if not path.exists():
        return [f"missing stage: {path}"]

    stage = Usd.Stage.Open(str(path))
    if stage is None:
        return [f"cannot open stage: {path}"]

    if not stage.GetDefaultPrim():
        errors.append(f"stage has no default prim: {path}")

    return errors


def raise_if_errors(errors: list[str], title: str) -> None:
    if errors:
        joined = "\n".join(f"- {error}" for error in errors)
        raise RuntimeError(f"{title}\n{joined}")


def _extend(report: dict[str, Any], messages: list[str], severity: str) -> None:
    report[severity].extend(messages)


def _check_missing_assets(report: dict[str, Any], manifest: dict[str, Any]) -> None:
    missing_path = manifest.get("missing_assets")
    if not missing_path:
        report["warnings"].append("manifest has no missing_assets report")
        return
    path = Path(missing_path)
    if not path.exists():
        report["errors"].append(f"missing missing_assets report: {path}")
        return
    data = _read_json(path, default={})
    missing_count = int(data.get("missing_count", len(data.get("missing_references", []))))
    report["checks"]["missing_assets"] = {
        "path": str(path),
        "missing_count": missing_count,
    }
    if missing_count:
        report["warnings"].append(f"source USDs have {missing_count} unresolved referenced assets")


def _check_source_audit(report: dict[str, Any], manifest: dict[str, Any]) -> None:
    source_audit_path = manifest.get("source_audit")
    if not source_audit_path:
        report["errors"].append("manifest has no source_audit report")
        return
    path = Path(source_audit_path)
    if not path.exists():
        report["errors"].append(f"missing source_audit report: {path}")
        return
    audit = _read_json(path, default={})
    report["checks"]["source_audit"] = {
        "path": str(path),
        "valid": bool(audit.get("valid", False)),
        "blocking": bool(audit.get("blocking", False)),
    }
    if not audit.get("valid", False):
        messages = audit.get("errors", []) or ["source asset audit failed"]
        if audit.get("require_complete_bundle", True):
            report["errors"].extend(f"source_audit: {message}" for message in messages)
        else:
            report["warnings"].extend(f"source_audit: {message}" for message in messages)


def _check_object_metadata(report: dict[str, Any], manifest: dict[str, Any]) -> None:
    layouts = {layout["id"]: layout for layout in manifest.get("layouts", [])}
    checked = 0
    for scenario in manifest.get("scenarios", []):
        metadata_path = scenario.get("object_metadata_path")
        if not metadata_path:
            report["errors"].append(f"scenario has no object metadata: {scenario.get('id')}")
            continue
        path = Path(metadata_path)
        if not path.exists():
            report["errors"].append(f"missing object metadata: {path}")
            continue
        layout = layouts.get(scenario.get("layout_id"))
        if not layout:
            report["errors"].append(f"missing layout for scenario: {scenario.get('id')}")
            continue
        objects = _read_json(path, default=[])
        zones = layout.get("spawn_zones", {})
        for obj in objects:
            checked += 1
            zone = zones.get(obj.get("zone"))
            if not zone:
                report["errors"].append(f"object has invalid zone: {obj.get('id')} {obj.get('zone')}")
                continue
            position = obj.get("position", [])
            if len(position) != 3:
                report["errors"].append(f"object has invalid position: {obj.get('id')}")
                continue
            if float(position[2]) < -0.001:
                report["errors"].append(f"object below floor: {obj.get('id')}")
            if not _inside_zone_xy(position, zone):
                report["warnings"].append(f"object outside spawn zone bounds: {obj.get('id')} {obj.get('zone')}")
    report["checks"]["object_metadata"] = {"objects_checked": checked}


def _check_stage_semantics(report: dict[str, Any], config: dict[str, Any], manifest: dict[str, Any]) -> None:
    limit = int(config.get("validation", {}).get("max_stage_semantic_checks", 20))
    checked = 0
    for scenario in manifest.get("scenarios", [])[:limit]:
        stage_path = Path(scenario.get("settled_usd_path") or scenario.get("usd_path", ""))
        if not stage_path.exists():
            report["errors"].append(f"missing scenario stage: {stage_path}")
            continue
        stage_errors = validate_stage_file(stage_path)
        report["errors"].extend(stage_errors)
        if stage_errors:
            continue
        checked += 1
        _check_stage_object_semantics(report, stage_path, scenario)
    report["checks"]["stage_semantics"] = {"scenarios_checked": checked}


def _check_stage_object_semantics(report: dict[str, Any], stage_path: Path, scenario: dict[str, Any]) -> None:
    from pxr import Usd

    metadata_path = scenario.get("object_metadata_path")
    if not metadata_path:
        return
    objects = _read_json(Path(metadata_path), default=[])
    stage = Usd.Stage.Open(str(stage_path))
    if stage is None:
        report["errors"].append(f"cannot open scenario stage: {stage_path}")
        return
    for obj in objects:
        prim_path = obj.get("prim_path")
        class_name = obj.get("class")
        prim = stage.GetPrimAtPath(prim_path)
        if not prim or not prim.IsValid():
            report["errors"].append(f"missing object prim: {prim_path}")
            continue
        if prim.GetCustomDataByKey("semantic_class") != class_name:
            report["warnings"].append(f"semantic class missing or mismatched: {prim_path}")


def _check_capture_outputs(report: dict[str, Any], config: dict[str, Any], out_root: Path) -> None:
    config_stem = Path(config.get("_config_path", "dataset")).stem
    capture_root = out_root / "captures" / config_stem
    if not capture_root.exists():
        report["warnings"].append(f"capture root not found; skipping capture validation: {capture_root}")
        report["checks"]["capture"] = {"checked": False}
        return
    capture_report_path = capture_root / "capture_report.json"
    if not capture_report_path.exists():
        report["warnings"].append(f"capture_report.json not found: {capture_report_path}")
        report["checks"]["capture"] = {"checked": False}
        return
    capture_report = _read_json(capture_report_path, default={})
    invalid_frames = [frame for frame in capture_report.get("frames", []) if not frame.get("valid", True)]
    for frame in invalid_frames:
        report["warnings"].append(f"invalid captured frame: {frame.get('frame_id')} {frame.get('reasons', [])}")
    report["checks"]["capture"] = {
        "checked": True,
        "frames": len(capture_report.get("frames", [])),
        "invalid_frames": len(invalid_frames),
        "normals_supported": capture_report.get("normals_supported"),
    }


def _inside_zone_xy(position: list[Any], zone: dict[str, Any]) -> bool:
    center = zone["center"]
    size = zone["size"]
    x = float(position[0])
    y = float(position[1])
    return (
        center[0] - size[0] * 0.5 <= x <= center[0] + size[0] * 0.5
        and center[1] - size[1] * 0.5 <= y <= center[1] + size[1] * 0.5
    )


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return default
