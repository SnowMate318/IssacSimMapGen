import omni.kit.app


EXTENSION_FOLDER = r"C:\projects\gen_dataset\exts"
EXTENSION_NAME = "warehouse.sdg_live"


manager = omni.kit.app.get_app().get_extension_manager()
manager.add_path(EXTENSION_FOLDER)
manager.set_extension_enabled_immediate(EXTENSION_NAME, True)

print(f"Enabled {EXTENSION_NAME}")
print(r"Now run: C:\projects\gen_dataset\run_live_sdg.bat scripts\live\preview_dataset_stage.py")
