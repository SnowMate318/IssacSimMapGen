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
    parser = argparse.ArgumentParser(description="Audit source warehouse USD dependencies and structural completeness.")
    parser.add_argument("--config", default="configs/dataset_smoke.yaml")
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    from isaacsim import SimulationApp

    simulation_app = SimulationApp({"headless": True})
    exit_code = 0
    try:
        from warehouse_sdg.asset_registry import scan_asset_registry, scan_missing_references, write_missing_report, write_registry
        from warehouse_sdg.config import load_config, output_root, resolve_source_usds
        from warehouse_sdg.source_audit import build_source_audit, write_source_audit
        from warehouse_sdg.validator import raise_if_errors, validate_source_usds

        config = load_config(PROJECT_ROOT / args.config)
        source_usds = resolve_source_usds(config)
        raise_if_errors(validate_source_usds(source_usds), "Source USD validation failed")

        out_root = output_root(config)
        metadata_root = out_root / "metadata"
        metadata_root.mkdir(parents=True, exist_ok=True)

        missing_report = scan_missing_references(source_usds)
        missing_assets_path = metadata_root / "missing_assets.json"
        write_missing_report(missing_report, missing_assets_path)

        registry = scan_asset_registry(source_usds)
        registry_path = metadata_root / "asset_registry.json"
        write_registry(registry, registry_path)

        source_audit = build_source_audit(config, source_usds, registry=registry, missing_report=missing_report)
        source_audit_path = metadata_root / "source_audit.json"
        write_source_audit(source_audit, source_audit_path)

        print(
            json.dumps(
                {
                    "valid": source_audit["valid"],
                    "report": str(source_audit_path),
                    "missing_references": source_audit["summary"]["missing_references"],
                },
                indent=2,
            ),
            flush=True,
        )
        if not source_audit["valid"]:
            raise SystemExit(1)
    except SystemExit:
        exit_code = 1
        raise
    except Exception:
        exit_code = 1
        traceback.print_exc()
    finally:
        simulation_app.close()
    if exit_code:
        raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
