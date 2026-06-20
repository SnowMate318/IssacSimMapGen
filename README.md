# Warehouse SDG Dataset

This project builds warehouse synthetic-data USD stages from the recovered
source asset bundle in `C:\workspace\warehouse_dataset` and writes generated
outputs to `C:\workspace\warehouse_dataset_generated`.

## Audit Source Assets

```bat
C:\isaacsim\python.bat scripts\audit_source_assets.py --config configs\dataset_smoke.yaml
```

## Build USDs

```bat
C:\isaacsim\python.bat scripts\build_dataset_usd.py --config configs\dataset_full.yaml
```

For a quick validation run:

```bat
C:\isaacsim\python.bat scripts\build_dataset_usd.py --config configs\dataset_smoke.yaml
```

## Capture Smoke Frames

```bat
C:\isaacsim\python.bat scripts\capture_dataset.py --config configs\dataset_smoke.yaml --max-frames 20
```

## Settle And Validate

Apply physics schemas and write settled scenario USDs for a small smoke subset:

```bat
C:\isaacsim\python.bat scripts\settle_dataset.py --config configs\dataset_smoke.yaml --max-scenarios 2
```

Validate generated metadata, source reference status, object zones, semantic labels, and captured frames:

```bat
C:\isaacsim\python.bat scripts\validate_dataset.py --config configs\dataset_smoke.yaml
```

## Live Preview

Run this once in the Isaac Sim Script Editor:

```python
exec(open(r"c:\projects\gen_dataset\scripts\bootstrap_sdg_live.py", encoding="utf-8").read())
```

Then trigger saved scripts from this project:

```bat
run_live_sdg.bat scripts\live\preview_dataset_stage.py --scenario layout_001_scenario_001
run_live_sdg.bat scripts\live\preview_dataset_stage.py --frame-id layout_001_scenario_001_frame_0001 --show-zones
```

The generator uses the hierarchy `Warehouse -> Layout -> Scenario -> Frame`.
Object placement is zone-based, scenario-based, and stratified by brightness,
object density, occlusion, and camera distance.

## Asset Note

The canonical source is now `warehouse_simple_data.usd`. It contains the four
warehouse variants under `/World/full_warehouse`, `/World/warehouse`,
`/World/warehouse_multiple_shelves`, and `/World/warehouse_with_forklifts`.
Layouts reference one of those roots, reset its root transform to the origin,
and keep the real floor, walls, ceiling, and lights from the source scene.

`metadata/source_audit.json` checks the full bundle and each configured source
scene root. Build and capture are blocked when `source_assets.require_complete_bundle`
is `true` and unresolved references or required warehouse structure are missing.
Source asset candidates are scanned as Xform assembly roots, so racks, pallets,
boxes, and forklifts are referenced as grouped scene assets instead of leaf mesh
parts where possible. Ceiling cameras default to fisheyeOpenCV metadata, with a
small pinhole distribution kept as a secondary camera model.
