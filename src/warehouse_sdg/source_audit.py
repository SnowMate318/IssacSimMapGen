from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from .asset_registry import scan_asset_registry, scan_missing_references


STRUCTURE_PATTERNS: dict[str, tuple[str, ...]] = {
    "floor": ("floor", "ground"),
    "wall": ("wall",),
    "ceiling": ("ceiling", "roof"),
    "light": ("light", "lamp"),
}

MAJOR_CLASSES = ("rack", "pallet", "forklift")


def build_source_audit(
    config: dict[str, Any],
    source_usds: list[Path],
    *,
    registry: dict[str, Any] | None = None,
    missing_report: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source_config = config.get("source_assets", {})
    required_structure = [str(item) for item in source_config.get("required_structure", ["floor", "wall", "ceiling", "light"])]
    max_unresolved = int(source_config.get("max_unresolved_references", 0))
    require_complete_bundle = bool(source_config.get("require_complete_bundle", True))

    if missing_report is None:
        missing_report = scan_missing_references(source_usds)
    if registry is None:
        registry = scan_asset_registry(source_usds)

    registry_by_source = _registry_by_source(registry)
    sources: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    missing_count = int(missing_report.get("missing_count", len(missing_report.get("missing_references", []))))
    unique_missing_assets = len({item.get("asset_path", "") for item in missing_report.get("missing_references", [])})
    if missing_count > max_unresolved:
        errors.append(f"unresolved referenced assets exceed limit: {missing_count} > {max_unresolved}")

    for usd_path in source_usds:
        source_report = _audit_source_usd(
            usd_path,
            required_structure=required_structure,
            registry_summary=registry_by_source.get(str(usd_path), {}),
            missing_references=missing_report.get("missing_references", []),
        )
        sources.append(source_report)
        if not source_report.get("exists", False):
            errors.append(f"missing source USD: {usd_path}")
            continue
        if not source_report.get("openable", False):
            errors.append(f"cannot open source USD: {usd_path}")
            continue
        if source_report["missing_required_structure"]:
            missing_names = ", ".join(source_report["missing_required_structure"])
            errors.append(f"source USD missing required structure [{missing_names}]: {usd_path}")

    source_scene_roots = _audit_source_scene_roots(config, required_structure)
    for scene_report in source_scene_roots:
        if not scene_report.get("exists", False):
            errors.append(f"missing source scene USD: {scene_report['usd_path']}")
            continue
        if not scene_report.get("openable", False):
            errors.append(f"cannot open source scene USD: {scene_report['usd_path']}")
            continue
        if not scene_report.get("prim_exists", False):
            errors.append(f"missing source scene root: {scene_report['usd_path']} {scene_report['prim_path']}")
            continue
        if scene_report["missing_required_structure"]:
            missing_names = ", ".join(scene_report["missing_required_structure"])
            errors.append(
                f"source scene root missing required structure [{missing_names}]: "
                f"{scene_report['usd_path']} {scene_report['prim_path']}"
            )

    major_counts = Counter()
    for source in sources:
        for class_name in MAJOR_CLASSES:
            major_counts[class_name] += int(source.get("class_candidate_counts", {}).get(class_name, 0))

    if major_counts["rack"] == 0:
        errors.append("no rack assembly root candidates found across the source bundle")
    if major_counts["pallet"] == 0:
        warnings.append("no pallet asset candidates found across the source bundle")
    if major_counts["forklift"] == 0:
        warnings.append("no forklift asset candidates found across the source bundle")

    recovery_roots = _summarize_recovery_roots(missing_report.get("missing_references", []))
    report = {
        "valid": len(errors) == 0,
        "blocking": require_complete_bundle and len(errors) > 0,
        "require_complete_bundle": require_complete_bundle,
        "max_unresolved_references": max_unresolved,
        "required_structure": required_structure,
        "errors": errors,
        "warnings": warnings,
        "summary": {
            "source_count": len(source_usds),
            "source_scene_root_count": len(source_scene_roots),
            "missing_references": missing_count,
            "unique_missing_assets": unique_missing_assets,
            "major_candidate_counts": dict(major_counts),
        },
        "recovery_roots": recovery_roots,
        "sources": sources,
        "source_scene_roots": source_scene_roots,
    }
    return report


def load_source_audit(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_source_audit(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def source_audit_blocks(config: dict[str, Any], report: dict[str, Any]) -> bool:
    require_complete_bundle = bool(config.get("source_assets", {}).get("require_complete_bundle", True))
    return require_complete_bundle and not bool(report.get("valid", False))


def source_audit_failure_message(report: dict[str, Any], report_path: Path) -> str:
    lines = [f"Source asset audit failed. See: {report_path}"]
    for message in report.get("errors", [])[:8]:
        lines.append(f"- {message}")
    if report.get("summary", {}).get("missing_references"):
        lines.append(
            f"- unresolved references: {report['summary']['missing_references']}"
        )
    recovery_roots = report.get("recovery_roots", [])[:3]
    for item in recovery_roots:
        lines.append(f"- recover folder: {item['directory']} ({item['count']} refs)")
    return "\n".join(lines)


def _audit_source_usd(
    usd_path: Path,
    *,
    required_structure: list[str],
    registry_summary: dict[str, Any],
    missing_references: list[dict[str, Any]],
) -> dict[str, Any]:
    from pxr import Usd

    report: dict[str, Any] = {
        "path": str(usd_path),
        "exists": usd_path.exists(),
        "openable": False,
        "default_prim": None,
        "missing_reference_count": sum(1 for item in missing_references if item.get("source_usd") == str(usd_path)),
        "structure_counts": {name: 0 for name in STRUCTURE_PATTERNS},
        "structure_samples": {name: [] for name in STRUCTURE_PATTERNS},
        "class_candidate_counts": {name: int(registry_summary.get("counts", {}).get(name, 0)) for name in MAJOR_CLASSES},
        "class_candidate_samples": {name: registry_summary.get("samples", {}).get(name, []) for name in MAJOR_CLASSES},
    }
    if not report["exists"]:
        report["missing_required_structure"] = list(required_structure)
        return report

    stage = Usd.Stage.Open(str(usd_path))
    if stage is None:
        report["missing_required_structure"] = list(required_structure)
        return report

    report["openable"] = True
    default_prim = stage.GetDefaultPrim()
    if default_prim:
        report["default_prim"] = str(default_prim.GetPath())

    for prim in stage.Traverse():
        labels = _structure_labels(prim.GetName())
        for label in labels:
            report["structure_counts"][label] += 1
            if len(report["structure_samples"][label]) < 5:
                report["structure_samples"][label].append(str(prim.GetPath()))

    report["missing_required_structure"] = [
        name for name in required_structure if int(report["structure_counts"].get(name, 0)) <= 0
    ]
    return report


def _structure_labels(name: str) -> list[str]:
    lowered = name.lower()
    matches = []
    for label, patterns in STRUCTURE_PATTERNS.items():
        if any(pattern in lowered for pattern in patterns):
            matches.append(label)
    return matches


def _audit_source_scene_roots(config: dict[str, Any], required_structure: list[str]) -> list[dict[str, Any]]:
    roots = config.get("source_scene_roots", [])
    if not roots:
        return []

    from pxr import Usd

    source_dir = Path(config["paths"]["source_usd_dir"])
    reports: list[dict[str, Any]] = []
    for item in roots:
        usd_path = (source_dir / str(item["usd"])).resolve()
        prim_path = str(item.get("prim_path", ""))
        report: dict[str, Any] = {
            "usd_path": str(usd_path),
            "prim_path": prim_path,
            "exists": usd_path.exists(),
            "openable": False,
            "prim_exists": False,
            "rack_fixed": bool(item.get("rack_fixed", True)),
            "structure_counts": {name: 0 for name in STRUCTURE_PATTERNS},
            "structure_samples": {name: [] for name in STRUCTURE_PATTERNS},
        }
        if not usd_path.exists():
            report["missing_required_structure"] = list(required_structure)
            reports.append(report)
            continue

        stage = Usd.Stage.Open(str(usd_path))
        if stage is None:
            report["missing_required_structure"] = list(required_structure)
            reports.append(report)
            continue

        report["openable"] = True
        root_prim = stage.GetPrimAtPath(prim_path) if prim_path else stage.GetDefaultPrim()
        if not root_prim or not root_prim.IsValid():
            report["missing_required_structure"] = list(required_structure)
            reports.append(report)
            continue

        report["prim_exists"] = True
        for prim in Usd.PrimRange(root_prim):
            labels = _structure_labels(prim.GetName())
            for label in labels:
                report["structure_counts"][label] += 1
                if len(report["structure_samples"][label]) < 5:
                    report["structure_samples"][label].append(str(prim.GetPath()))

        report["missing_required_structure"] = [
            name for name in required_structure if int(report["structure_counts"].get(name, 0)) <= 0
        ]
        reports.append(report)
    return reports


def _registry_by_source(registry: dict[str, Any]) -> dict[str, dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = defaultdict(lambda: {"counts": Counter(), "samples": defaultdict(list)})
    for class_name, candidates in registry.get("classes", {}).items():
        for candidate in candidates:
            source = candidate.get("asset_path")
            if not source:
                continue
            grouped[source]["counts"][class_name] += 1
            samples = grouped[source]["samples"][class_name]
            if len(samples) < 5:
                samples.append(candidate.get("prim_path"))
    return grouped


def _summarize_recovery_roots(missing_references: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for item in missing_references:
        asset_path = str(item.get("asset_path", ""))
        if not asset_path:
            continue
        directory = asset_path.rsplit("/", 1)[0] if "/" in asset_path else asset_path
        entry = grouped.setdefault(directory, {"directory": directory, "count": 0, "samples": []})
        entry["count"] += 1
        if len(entry["samples"]) < 5:
            entry["samples"].append(asset_path)

    return sorted(grouped.values(), key=lambda item: item["count"], reverse=True)
