from __future__ import annotations

import json
import runpy
import sys
import traceback
from pathlib import Path

import carb
import carb.eventdispatcher
import omni.ext
import omni.kit.app


class Extension(omni.ext.IExt):
    def on_startup(self, ext_id):
        self._project_root = Path(__file__).resolve().parents[4]
        self._live_dir = self._project_root / ".sdg_live"
        self._command_path = self._live_dir / "command.json"
        self._status_path = self._live_dir / "status.txt"
        self._last_mtime_ns = None
        self._last_command_id = None
        self._running = False

        self._live_dir.mkdir(parents=True, exist_ok=True)
        if self._command_path.exists():
            self._last_mtime_ns = self._command_path.stat().st_mtime_ns
        self._write_status("ready")
        self._subscription = carb.eventdispatcher.get_eventdispatcher().observe_event(
            event_name=omni.kit.app.GLOBAL_EVENT_UPDATE,
            on_event=self._on_update,
            observer_name="warehouse.sdg_live._on_update",
        )
        carb.log_info(f"Warehouse SDG Live Runner watching {self._command_path}")

    def on_shutdown(self):
        self._subscription = None
        self._write_status("stopped")

    def _on_update(self, _event):
        if self._running or not self._command_path.exists():
            return

        mtime_ns = self._command_path.stat().st_mtime_ns
        if mtime_ns == self._last_mtime_ns:
            return
        self._last_mtime_ns = mtime_ns

        try:
            command = json.loads(self._command_path.read_text(encoding="utf-8-sig"))
            command_id = str(command.get("id") or mtime_ns)
            if command_id == self._last_command_id:
                return
            self._last_command_id = command_id
            self._run_script(command)
        except Exception:
            message = traceback.format_exc()
            carb.log_error(message)
            self._write_status(f"error\n{message}")

    def _run_script(self, command):
        script_value = command.get("script") or "scripts/live/preview_dataset_stage.py"
        script_path = Path(script_value)
        if not script_path.is_absolute():
            script_path = self._project_root / script_path
        script_path = script_path.resolve()

        if not script_path.is_relative_to(self._project_root):
            raise ValueError(f"Refusing to run script outside project: {script_path}")
        if not script_path.exists():
            raise FileNotFoundError(f"Live script not found: {script_path}")

        args = [str(value) for value in command.get("args", [])]
        carb.log_info(f"Warehouse SDG Live Runner executing {script_path}")
        self._write_status(f"running\n{script_path}")

        old_argv = sys.argv[:]
        self._running = True
        try:
            sys.argv = [str(script_path), *args]
            runpy.run_path(
                str(script_path),
                init_globals={"PROJECT_ROOT": str(self._project_root), "LIVE_COMMAND": command},
                run_name="__main__",
            )
        finally:
            sys.argv = old_argv
            self._running = False

        self._write_status(f"ok\n{script_path}")
        carb.log_info(f"Warehouse SDG Live Runner finished {script_path}")

    def _write_status(self, message):
        try:
            self._live_dir.mkdir(parents=True, exist_ok=True)
            self._status_path.write_text(message, encoding="utf-8")
        except Exception:
            pass
