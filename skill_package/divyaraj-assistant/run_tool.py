"""Standalone tool runner and library for Divyaraj Assistant Skill."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

# Database path
DATA_DIR = Path.home() / ".divyaraj"
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "divyaraj_skill.db"

ALLOWED_APPS = {
    "notepad": "notepad.exe",
    "calc": "calc.exe",
    "calculator": "calc.exe",
    "explorer": "explorer.exe",
    "code": "code.cmd",
    "terminal": "wt.exe",
    "cmd": "cmd.exe",
}


def _get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """
    )
    conn.commit()
    return conn


def create_note(args: dict[str, Any]) -> str:
    title = str(args.get("title", "")).strip()
    content = str(args.get("content", "")).strip()
    if not title or not content:
        raise ValueError("create_note requires non-empty 'title' and 'content'.")
    with _get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "INSERT INTO notes (title, content) VALUES (?, ?)", (title, content)
        )
        conn.commit()
        note_id = cursor.lastrowid
    return f"Created note #{note_id}: {title}"


def list_notes(args: dict[str, Any]) -> str:
    with _get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, title, content, created_at FROM notes ORDER BY id ASC"
        )
        rows = cursor.fetchall()
    if not rows:
        return "No notes found in the database."
    output = []
    for note_id, title, content, created_at in rows:
        output.append(f"#{note_id} [{created_at}] {title}\n  {content}")
    return "\n\n".join(output)


def search_notes(args: dict[str, Any]) -> str:
    query = str(args.get("query", "")).strip()
    if not query:
        raise ValueError("search_notes requires a non-empty 'query'.")
    like_query = f"%{query}%"
    with _get_db() as conn:
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, title, content, created_at FROM notes "
            "WHERE title LIKE ? OR content LIKE ? ORDER BY id DESC",
            (like_query, like_query),
        )
        rows = cursor.fetchall()
    if not rows:
        return f"No notes matching '{query}' were found."
    output = [f"Found {len(rows)} matching note(s):"]
    for note_id, title, content, created_at in rows:
        output.append(f"#{note_id} [{created_at}] {title}\n  {content}")
    return "\n\n".join(output)


def open_app(args: dict[str, Any]) -> str:
    app_key = str(args.get("app", "")).strip().lower()
    if not app_key:
        raise ValueError("open_app requires an application name.")
    executable = ALLOWED_APPS.get(app_key)
    if not executable:
        available = ", ".join(sorted(ALLOWED_APPS.keys()))
        raise ValueError(
            f"'{app_key}' is not allowlisted. Available applications: {available}"
        )
    try:
        subprocess.Popen([executable], shell=False)
        return f"Successfully opened {app_key} ({executable})."
    except OSError as err:
        return f"Failed to open {app_key}: {err}"


def get_time(args: dict[str, Any]) -> str:
    now = datetime.now().astimezone()
    formatted = now.strftime("%A, %B %d, %Y %I:%M:%S %p %Z")
    return f"Current local time: {formatted} (ISO: {now.isoformat(timespec='seconds')})"


def web_search(args: dict[str, Any]) -> str:
    query = str(args.get("query", "")).strip()
    if not query:
        raise ValueError("web_search requires a non-empty 'query'.")
    try:
        from duckduckgo_search import DDGS

        results = DDGS().text(query, max_results=3)
        if not results:
            return "No web results found."
        items = []
        for res in results[:3]:
            items.append(
                f"Title: {res.get('title')}\nURL: {res.get('href')}\n"
                f"Snippet: {res.get('body')}"
            )
        return "\n\n".join(items)
    except Exception as err:
        # Fallback to urllib DuckDuckGo instant answer API
        import urllib.parse
        import urllib.request

        url = f"https://api.duckduckgo.com/?q={urllib.parse.quote(query)}&format=json&no_html=1&skip_disambig=1"
        req = urllib.request.Request(
            url, headers={"User-Agent": "DivyarajAssistant/1.0"}
        )
        with urllib.request.urlopen(req, timeout=5) as response:
            data = json.loads(response.read().decode("utf-8"))
            abstract = data.get("AbstractText") or data.get("Heading")
            if abstract:
                source = data.get("AbstractURL", "")
                return f"DuckDuckGo Answer:\n{abstract}\nSource: {source}"
            return (
                "DuckDuckGo search completed without direct abstract. "
                f"(Error details: {err})"
            )


TOOLS = {
    "create_note": create_note,
    "list_notes": list_notes,
    "search_notes": search_notes,
    "open_app": open_app,
    "get_time": get_time,
    "web_search": web_search,
}


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: python run_tool.py <tool_name> ['<json_arguments>']")
        print(f"Available tools: {', '.join(sorted(TOOLS.keys()))}")
        sys.exit(1)

    tool_name = sys.argv[1].strip()
    if tool_name not in TOOLS:
        print(
            f"Error: Unknown tool '{tool_name}'. Available tools: "
            f"{', '.join(sorted(TOOLS.keys()))}",
            file=sys.stderr,
        )
        sys.exit(1)

    args: dict[str, Any] = {}
    if len(sys.argv) >= 3 and sys.argv[2].strip():
        raw_args = sys.argv[2].strip()
        try:
            parsed = json.loads(raw_args)
            if isinstance(parsed, dict):
                args = parsed
        except Exception:
            try:
                import ast

                parsed = ast.literal_eval(raw_args)
                if isinstance(parsed, dict):
                    args = parsed
            except Exception as err:
                print(f"Error: Arguments must be valid JSON: {err}", file=sys.stderr)
                sys.exit(1)

    try:
        result = TOOLS[tool_name](args)
        print(result)
    except Exception as err:
        print(f"Error executing tool '{tool_name}': {err}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
