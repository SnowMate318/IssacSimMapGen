from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


CLASS_PATTERNS: dict[str, tuple[str, ...]] = {
    "floor": ("floor", "groundplane"),
    "wall": ("wall",),
    "light": ("lamp", "light"),
    "ceiling": ("ceiling", "roof"),
    "pallet": ("pallet", "palette", "palletbin"),
    "box": ("cardbox", "carton", "crate", "klt"),
    "forklift": ("forklift",),
    "cone": ("trafficcone", "cone"),
    "sign": ("sign", "aislesign", "wetfloor"),
    "barrel": ("barrel", "barel"),
    "obstacle": ("obstacle", "debris", "plastic", "cart"),
    "worker": ("worker", "person", "human"),
    "robot": ("robot", "amr", "agv"),
}

CLASS_NAMES = ("rack", *CLASS_PATTERNS.keys())


def detect_class(name: str) -> str | None:
    lowered = name.lower()
    if _looks_like_environment_root(lowered):
        return None
    if _looks_like_rack_name(lowered):
        return "rack"
    for class_name, patterns in CLASS_PATTERNS.items():
        if any(pattern in lowered for pattern in patterns):
            return class_name
    return None


def scan_asset_registry(source_usds: list[Path], max_candidates_per_class: int = 40) -> dict[str, Any]:
    from pxr import Usd, UsdGeom

    registry: dict[str, Any] = {
        "sources": [],
        "classes": {class_name: [] for class_name in CLASS_NAMES},
        "missing_references": [],
        "has_unresolved_references": False,
        "source_lighting": {},
    }
    source_light_values: list[float] = []

    missing_report = scan_missing_references(source_usds)
    registry["missing_references"] = missing_report["missing_references"]
    registry["has_unresolved_references"] = bool(missing_report["missing_references"])

    for usd_path in source_usds:
        source_entry = {"path": str(usd_path), "exists": usd_path.exists(), "default_prim": None}
        if not usd_path.exists():
            registry["sources"].append(source_entry)
            continue

        stage = Usd.Stage.Open(str(usd_path))
        if stage is None:
            source_entry["openable"] = False
            registry["sources"].append(source_entry)
            continue

        source_entry["openable"] = True
        default_prim = stage.GetDefaultPrim()
        if default_prim:
            source_entry["default_prim"] = str(default_prim.GetPath())

        bbox_cache = UsdGeom.BBoxCache(Usd.TimeCode.Default(), [UsdGeom.Tokens.default_, UsdGeom.Tokens.render])
        seen_candidates: dict[str, set[str]] = {class_name: set() for class_name in CLASS_NAMES}
        for prim in stage.Traverse():
            source_light_values.extend(_light_intensities_for_prim(prim))
            class_name = detect_class(prim.GetName())
            if class_name is None:
                continue

            candidate = _candidate_from_prim(usd_path, prim, class_name, bbox_cache)
            if candidate is None:
                continue
            if not _is_usable_candidate(class_name, candidate):
                continue

            candidates = registry["classes"][class_name]
            if len(candidates) >= max_candidates_per_class:
                continue

            candidate_key = f"{candidate['asset_path']}|{candidate['prim_path']}"
            if candidate_key in seen_candidates[class_name]:
                continue
            seen_candidates[class_name].add(candidate_key)
            candidates.append(candidate)

        source_entry["missing_reference_count"] = sum(
            1 for item in registry["missing_references"] if item["source_usd"] == str(usd_path)
        )
        registry["sources"].append(source_entry)

    registry["source_lighting"] = _lighting_summary(source_light_values)
    return registry


def scan_missing_references(source_usds: list[Path]) -> dict[str, Any]:
    missing: list[dict[str, str]] = []
    for usd_path in source_usds:
        if not usd_path.exists():
            missing.append(
                {
                    "source_usd": str(usd_path),
                    "asset_path": str(usd_path),
                    "resolved_path": str(usd_path),
                    "reason": "source_usd_missing",
                }
            )
            continue

        seen: set[str] = set()
        for asset_path in _referenced_assets(usd_path):
            resolved = _resolve_asset_path(usd_path, asset_path)
            key = f"{usd_path}|{asset_path}|{resolved}"
            if key in seen:
                continue
            seen.add(key)
            if resolved and Path(resolved).exists():
                continue
            missing.append(
                {
                    "source_usd": str(usd_path),
                    "asset_path": asset_path,
                    "resolved_path": resolved or "",
                    "reason": "unresolved_reference",
                }
            )

    return {
        "source_usds": [str(path) for path in source_usds],
        "missing_count": len(missing),
        "missing_references": missing,
    }


def write_missing_report(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def write_registry(registry: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(registry, indent=2), encoding="utf-8")


def load_registry(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def pick_asset(registry: dict[str, Any], class_name: str, index: int) -> dict[str, Any] | None:
    candidates = registry.get("classes", {}).get(class_name, [])
    if not candidates:
        return None
    return candidates[index % len(candidates)]


def _candidate_from_prim(usd_path: Path, prim: Any, class_name: str, bbox_cache: Any) -> dict[str, Any] | None:
    reference_prim = _reference_prim_for_class(prim, class_name)
    if reference_prim is None:
        return None

    bbox = _bbox_for_prim(reference_prim, bbox_cache)
    return {
        "asset_path": str(usd_path),
        "prim_path": str(reference_prim.GetPath()),
        "name": reference_prim.GetName(),
        "type_name": reference_prim.GetTypeName(),
        "matched_prim_path": str(prim.GetPath()),
        "matched_name": prim.GetName(),
        **bbox,
    }


def _is_usable_candidate(class_name: str, candidate: dict[str, Any]) -> bool:
    name = f"{candidate.get('name', '')} {candidate.get('prim_path', '')}".lower()
    if any(token in name for token in ("sticker", "decal", "label")):
        return False

    size = [float(value) for value in candidate.get("bbox_size", [0.0, 0.0, 0.0])]
    if class_name == "sign":
        # The source USD has many flat wall/floor signs with zero or near-zero
        # thickness. They are valid attached details, but invalid as standalone
        # spawned floor objects.
        return min(size[0], size[1]) >= 0.03 and max(size[0], size[1]) >= 0.20 and size[2] >= 0.25
    if class_name == "box":
        return size[2] >= 0.10
    return True


def _reference_prim_for_class(prim: Any, class_name: str) -> Any | None:
    return _highest_class_xform(prim, class_name)


def _highest_class_xform(prim: Any, class_name: str) -> Any | None:
    candidate = None
    current = prim
    while current and current.IsValid():
        name = current.GetName()
        if _looks_like_environment_root(name.lower()):
            break
        if current.GetTypeName() == "Xform" and _name_matches_class(name, class_name):
            candidate = current
        current = current.GetParent()
    return candidate


def _name_matches_class(name: str, class_name: str) -> bool:
    lowered = name.lower()
    if class_name == "rack":
        return _looks_like_rack_name(lowered)
    return any(pattern in lowered for pattern in CLASS_PATTERNS.get(class_name, ()))


def _bbox_for_prim(prim: Any, bbox_cache: Any) -> dict[str, list[float]]:
    box = bbox_cache.ComputeLocalBound(prim).ComputeAlignedBox()
    minimum = box.GetMin()
    maximum = box.GetMax()
    center = [(float(minimum[i]) + float(maximum[i])) * 0.5 for i in range(3)]
    size = [max(0.0, float(maximum[i]) - float(minimum[i])) for i in range(3)]
    return {
        "bbox_center": [round(value, 6) for value in center],
        "bbox_size": [round(value, 6) for value in size],
    }


def _light_intensities_for_prim(prim: Any) -> list[float]:
    type_name = str(prim.GetTypeName()).lower()
    if "light" not in type_name:
        return []

    values: list[float] = []
    for attr_name in ("inputs:intensity", "intensity"):
        attr = prim.GetAttribute(attr_name)
        if not attr:
            continue
        value = attr.Get()
        if value is None:
            continue
        try:
            intensity = float(value)
        except (TypeError, ValueError):
            continue
        if intensity > 0.0:
            values.append(intensity)
    return values


def _lighting_summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {
            "light_count": 0,
            "baseline_intensity": 400000.0,
            "source_has_lights": False,
            "note": "fallback baseline; no source light intensities found",
        }

    ordered = sorted(values)
    return {
        "light_count": len(ordered),
        "min_intensity": round(ordered[0], 3),
        "p25_intensity": round(_percentile(ordered, 0.25), 3),
        "baseline_intensity": round(_percentile(ordered, 0.50), 3),
        "p75_intensity": round(_percentile(ordered, 0.75), 3),
        "max_intensity": round(ordered[-1], 3),
        "source_has_lights": True,
    }


def _percentile(ordered_values: list[float], fraction: float) -> float:
    if not ordered_values:
        return 0.0
    index = max(0, min(len(ordered_values) - 1, int(round((len(ordered_values) - 1) * fraction))))
    return ordered_values[index]


def _looks_like_rack_name(lowered: str) -> bool:
    if "bracket" in lowered:
        return False
    return (
        "rackshelf" in lowered
        or "rackpile" in lowered
        or "shelf" in lowered
        or lowered.startswith("rack")
        or "_rack" in lowered
    )


def _looks_like_environment_root(lowered: str) -> bool:
    return lowered in {
        "warehouse",
        "full_warehouse",
        "warehouse_multiple_shelves",
        "warehouse_with_forklifts",
    }


def _referenced_assets(usd_path: Path) -> list[str]:
    assets: list[str] = []
    try:
        from pxr import UsdUtils

        result = UsdUtils.ComputeAllDependencies(str(usd_path))
        if isinstance(result, tuple) and len(result) >= 3:
            assets.extend(str(item) for item in result[2])
    except Exception:
        pass

    assets.extend(_referenced_assets_from_text(usd_path))
    return sorted(set(item for item in assets if item and item != str(usd_path)))


def _referenced_assets_from_text(usd_path: Path) -> list[str]:
    try:
        text = usd_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    return re.findall(r"@([^@]+\.usd[ac]?)@", text, flags=re.IGNORECASE)


def _resolve_asset_path(source_usd: Path, asset_path: str) -> str:
    normalized = asset_path.replace("\\", "/")
    if normalized.startswith(("omniverse://", "http://", "https://")):
        return ""
    if re.match(r"^[A-Za-z]:/", normalized):
        return str(Path(normalized))
    return str((source_usd.parent / normalized).resolve())
