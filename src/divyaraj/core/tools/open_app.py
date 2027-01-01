"""Allowlisted desktop application launcher."""

import os
import re
import shutil
import subprocess
import webbrowser

from divyaraj.config import load_settings
from divyaraj.core.tools.base import Tool
from divyaraj.core.tools.registry import register

_URI_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:(?![\\/])")


def _launch_uri(executable: str, app_name: str) -> str:
    """Open an http(s) URL or OS URI scheme, raising if no handler succeeds."""
    if executable.startswith(("http://", "https://")):
        if not webbrowser.open(executable):
            raise RuntimeError(f"Could not open {app_name} in your browser.")
        return f"Opened {app_name} in your browser."

    if hasattr(os, "startfile"):
        try:
            os.startfile(executable)
            return f"Opened {app_name}."
        except OSError as error:
            raise RuntimeError(f"Could not open {app_name}: {error}") from error

    if webbrowser.open(executable):
        return f"Opened {app_name}."
    raise RuntimeError(f"Could not open {app_name}: no handler available.")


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

        if _URI_SCHEME_RE.match(executable):
            return _launch_uri(executable, app_name)

        if app_name == "idle" or executable == "idle":
            py_bin = (
                shutil.which("pythonw")
                or shutil.which("python")
                or r"C:\Program Files\Python311\pythonw.exe"
            )
            try:
                subprocess.Popen([py_bin, "-m", "idlelib"], shell=False)
            except OSError as error:
                raise RuntimeError(f"Could not open {app_name}: {error}") from error
            return f"Opened {app_name}."

        try:
            subprocess.Popen([executable], shell=False)
            return f"Opened {app_name}."
        except OSError as popen_error:
            if hasattr(os, "startfile"):
                try:
                    os.startfile(executable)
                    return f"Opened {app_name}."
                except OSError:
                    pass
            raise RuntimeError(
                f"Could not open {app_name}: {popen_error}"
            ) from popen_error
