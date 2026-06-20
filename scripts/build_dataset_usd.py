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
    parser = argparse.ArgumentParser(description="Build warehouse SDG USD stages.")
    parser.add_argument("--config", default="configs/dataset_full.yaml")
    parser.add_argument("--max-layouts", type=int, default=None)
    parser.add_argument("--max-scenarios-per-layout", type=int, default=None)
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    from isaacsim import SimulationApp

    simulation_app = SimulationApp({"headless": True})
    exit_code = 0
    try:
        from warehouse_sdg.asset_registry import scan_asset_registry, scan_missing_references, write_missing_report, write_registry
        from warehouse_sdg.camera_generator import generate_frame_plan
        from warehouse_sdg.config import load_config, output_root, resolve_source_usds
        from warehouse_sdg.layout_generator import generate_layouts
        from warehouse_sdg.object_spawner import sample_objects
        from warehouse_sdg.scenario_generator import generate_scenarios
        from warehouse_sdg.source_audit import (
            build_source_audit,
            source_audit_blocks,
            source_audit_failure_message,
            write_source_audit,
        )
        from warehouse_sdg.usd_builder import UsdDatasetBuilder, usd_asset_path
        from warehouse_sdg.validator import (
            raise_if_errors,
            validate_manifest,
            validate_source_usds,
            validate_stage_file,
        )

        config = load_config(PROJECT_ROOT / args.config)
        source_usds = resolve_source_usds(config)
        raise_if_errors(validate_source_usds(source_usds), "Source USD validation failed")

        out_root = output_root(config)
        out_root.mkdir(parents=True, exist_ok=True)
        (out_root / "metadata").mkdir(parents=True, exist_ok=True)
        scenario_metadata_root = out_root / "metadata" / "scenarios"
        scenario_metadata_root.mkdir(parents=True, exist_ok=True)

        missing_report = scan_missing_references(source_usds)
        missing_assets_path = out_root / "metadata" / "missing_assets.json"
        write_missing_report(missing_report, missing_assets_path)
        registry = scan_asset_registry(source_usds)
        _apply_source_lighting(config, registry)
        registry_path = out_root / "metadata" / "asset_registry.json"
        write_registry(registry, registry_path)
        source_audit = build_source_audit(config, source_usds, registry=registry, missing_report=missing_report)
        source_audit_path = out_root / "metadata" / "source_audit.json"
        write_source_audit(source_audit, source_audit_path)
        if source_audit_blocks(config, source_audit):
            raise RuntimeError(source_audit_failure_message(source_audit, source_audit_path))

        layouts = generate_layouts(config)
        if args.max_layouts is not None:
            layouts = layouts[: args.max_layouts]

        scenarios = generate_scenarios(config, layouts)
        if args.max_scenarios_per_layout is not None:
            filtered = []
            for scenario in scenarios:
                if int(scenario["scenario_index"]) <= args.max_scenarios_per_layout:
                    filtered.append(scenario)
            scenarios = filtered

        layouts_by_id = {layout["id"]: layout for layout in layouts}
        builder = UsdDatasetBuilder(config, out_root, source_usds, registry)
        base_path = builder.build_base()
        layout_paths = {layout["id"]: builder.build_layout(base_path, layout) for layout in layouts}

        manifest = {
            "dataset": config["dataset"],
            "config_path": str((PROJECT_ROOT / args.config).resolve()),
            "output_root": str(out_root),
            "source_usds": [usd_asset_path(path) for path in source_usds],
            "asset_registry": usd_asset_path(registry_path),
            "missing_assets": usd_asset_path(missing_assets_path),
            "source_audit": usd_asset_path(source_audit_path),
            "source_audit_valid": bool(source_audit.get("valid", False)),
            "source_assets_enabled": bool(config.get("objects", {}).get("use_source_assets", False))
            and bool(source_audit.get("valid", False))
            and (
                bool(config.get("objects", {}).get("allow_unresolved_source_assets", False))
                or not bool(registry.get("has_unresolved_references", False))
            ),
            "base_usd": usd_asset_path(base_path),
            "layouts": [],
            "scenarios": [],
            "frames": [],
        }

        preview_scenario_path = None
        for layout in layouts:
            layout_entry = dict(layout)
            layout_entry["usd_path"] = usd_asset_path(layout_paths[layout["id"]])
            manifest["layouts"].append(layout_entry)

        for scenario in scenarios:
            layout = layouts_by_id[scenario["layout_id"]]
            objects = sample_objects(config, layout, scenario, registry)
            frames = generate_frame_plan(config, layout, scenario)
            scenario_base = f"/World/Generated/{layout['id']}/Scenarios/{scenario['id']}"
            objects = [_with_object_prim_path(obj, f"{scenario_base}/Objects/{obj['id']}") for obj in objects]
            object_metadata_path = scenario_metadata_root / f"{scenario['id']}_objects.json"
            object_metadata_path.write_text(json.dumps(objects, indent=2), encoding="utf-8")
            scenario_path = builder.build_scenario(layout_paths[layout["id"]], layout, scenario, objects, frames)
            if preview_scenario_path is None:
                preview_scenario_path = scenario_path

            scenario_entry = {
                "id": scenario["id"],
                "layout_id": layout["id"],
                "split": scenario["split"],
                "scenario_type": scenario["scenario_type"],
                "randomization": scenario["randomization"],
                "stratum": scenario["stratum"],
                "seed": scenario["seed"],
                "usd_path": usd_asset_path(scenario_path),
                "object_metadata_path": usd_asset_path(object_metadata_path),
                "object_count": len(objects),
                "frame_count": len(frames),
            }
            manifest["scenarios"].append(scenario_entry)

            for frame in frames:
                frame = dict(frame)
                frame["scenario_usd_path"] = usd_asset_path(scenario_path)
                frame["camera_prim_path"] = (
                    f"/World/Generated/{layout['id']}/Scenarios/{scenario['id']}/Cameras/{frame['camera_id']}"
                )
                frame["lighting_prim_path"] = (
                    f"/World/Generated/{layout['id']}/Scenarios/{scenario['id']}/Lights/{frame['lighting_id']}"
                )
                frame["object_metadata_path"] = usd_asset_path(object_metadata_path)
                manifest["frames"].append(frame)

        final_path = builder.build_final_stage(base_path, preview_scenario_path, manifest)
        manifest["final_usd"] = usd_asset_path(final_path)

        manifest_path = out_root / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        frames_path = out_root / "frames.jsonl"
        with frames_path.open("w", encoding="utf-8") as handle:
            for frame in manifest["frames"]:
                handle.write(json.dumps(frame, ensure_ascii=False) + "\n")

        raise_if_errors(validate_manifest(manifest), "Manifest validation failed")
        raise_if_errors(validate_stage_file(final_path), "Final USD validation failed")

        summary = {
            "final_usd": str(final_path),
            "manifest": str(manifest_path),
            "asset_registry": str(registry_path),
            "source_audit": str(source_audit_path),
            "layouts": len(manifest["layouts"]),
            "scenarios": len(manifest["scenarios"]),
            "frames": len(manifest["frames"]),
        }
        print(json.dumps(summary, indent=2), flush=True)
    except Exception:
        exit_code = 1
        traceback.print_exc()
    finally:
        simulation_app.close()
    if exit_code:
        raise SystemExit(exit_code)


def _with_object_prim_path(obj: dict, prim_path: str) -> dict:
    result = dict(obj)
    result["prim_path"] = prim_path
    return result


def _apply_source_lighting(config: dict, registry: dict) -> None:
    lighting = config.setdefault("lighting", {})
    source_lighting = registry.get("source_lighting", {})
    baseline = source_lighting.get("baseline_intensity")
    if baseline is not None:
        lighting["source_baseline_intensity"] = float(baseline)
    lighting["source_lighting_summary"] = source_lighting


if __name__ == "__main__":
    main()
