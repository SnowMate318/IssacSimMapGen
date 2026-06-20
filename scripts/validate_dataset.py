from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = PROJECT_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate generated warehouse SDG metadata and captures.")
    parser.add_argument("--config", default="configs/dataset_smoke.yaml")
    return parser.parse_args()


def main() -> None:
    from isaacsim import SimulationApp

    simulation_app = SimulationApp({"headless": True})
    exit_code = 0
    try:
        _run_validation(parse_args())
    except Exception:
        exit_code = 1
        raise
    finally:
        simulation_app.close()
    if exit_code:
        raise SystemExit(exit_code)


def _run_validation(args: argparse.Namespace) -> None:
    from warehouse_sdg.config import load_config, output_root
    from warehouse_sdg.source_audit import load_source_audit
    from warehouse_sdg.validator import build_dataset_validation_report

    config = load_config(PROJECT_ROOT / args.config)
    out_root = output_root(config)
    manifest_path = out_root / "manifest.json"
    source_audit_path = out_root / "metadata" / "source_audit.json"
    if not manifest_path.exists():
        if source_audit_path.exists():
            source_audit = load_source_audit(source_audit_path)
            report_path = out_root / "metadata" / "validation_report.json"
            report = {
                "valid": bool(source_audit.get("valid", False)),
                "errors": [f"source_audit: {message}" for message in source_audit.get("errors", [])],
                "warnings": [f"source_audit: {message}" for message in source_audit.get("warnings", [])],
                "checks": {"source_audit": {"path": str(source_audit_path), "valid": bool(source_audit.get("valid", False))}},
            }
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            print(json.dumps({"valid": report["valid"], "report": str(report_path)}, indent=2), flush=True)
            if not report["valid"]:
                raise SystemExit(1)
            return
        raise FileNotFoundError(f"Manifest not found: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    report = build_dataset_validation_report(config, manifest, out_root)
    report_path = out_root / "metadata" / "validation_report.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    print(json.dumps({"valid": report["valid"], "report": str(report_path)}, indent=2), flush=True)
    if not report["valid"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
