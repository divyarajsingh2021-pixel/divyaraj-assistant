"""Allowlisted desktop application launcher."""

import subprocess

from divyaraj.config import load_settings
from divyaraj.core.tools.base import Tool
from divyaraj.core.tools.registry import register


@register
class OpenAppTool(Tool):
    """Open an explicitly allowlisted application."""

    name = "open_app"
    description = "Open an application from the configured app allowlist."
    risky = True
    args_schema: dict[str, object] = {
        "type": "object",
        "properties": {
            "app": {
                "type": "string",
                "description": "Allowlisted application name, e.g. notepad.",
            }
        },
        "required": ["app"],
        "additionalProperties": False,
    }

    def run(self, arguments: dict[str, object]) -> str:
        """Launch an allowlisted application without invoking a shell."""
        app = arguments.get("app")
        if not isinstance(app, str) or not app.strip():
            raise ValueError("open_app requires an application name.")
        app_name = app.strip().casefold()
        allowed_apps = load_settings().allowed_apps
        executable = allowed_apps.get(app_name)
        if executable is None:
            raise ValueError(
                f"'{app_name}' is not allowlisted. Configured apps: "
                f"{', '.join(sorted(allowed_apps)) or 'none'}."
            )
        if executable.startswith(("http://", "https://")):
            import webbrowser

            webbrowser.open(executable)
            return f"Opened {app_name} in your browser."

        if app_name == "idle" or executable == "idle":
            import shutil

            py_bin = (
                shutil.which("pythonw")
                or shutil.which("python")
                or r"C:\Program Files\Python311\pythonw.exe"
            )
            subprocess.Popen([py_bin, "-m", "idlelib"])
            return f"Opened {app_name}."

        import os

        if ":" in executable and not executable.endswith(".exe"):
            if hasattr(os, "startfile"):
                try:
                    os.startfile(executable)
                    return f"Opened {app_name}."
                except Exception:
                    pass

        try:
            subprocess.Popen([executable], shell=False)
        except OSError:
            if hasattr(os, "startfile"):
                try:
                    os.startfile(executable)
                    return f"Opened {app_name}."
                except Exception:
                    pass
            import webbrowser

            webbrowser.open(executable)
        return f"Opened {app_name}."
