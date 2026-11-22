---
name: divyaraj-assistant
description: Voice-first personal assistant and desktop automation skill. Control Windows apps, manage persistent notes, search the web, query local Ollama models, and perform system tasks.
---

# Divyaraj Assistant Skill

Divyaraj Assistant is an open-source personal AI assistant skill designed for desktop automation, persistent notes, local intelligence, and task execution.

Use this skill when you need to:
- Save, read, search, or organize personal notes in a persistent local database.
- Safely launch applications on Windows.
- Check current local time and timestamps.
- Run private, offline web searches without API keys.
- Query local Ollama models or control assistant tasks.

## Tool Execution

Run any tool using the bundled Python runner:

```bash
python run_tool.py <tool_name> '<json_arguments>'
```

### Available Tools & Arguments

#### 1. `create_note`
Saves a note to the local persistent SQLite database.
* Arguments:
  * `title` (string, required): Short title of the note.
  * `content` (string, required): Full text content of the note.
* Example:
  ```bash
  python run_tool.py create_note '{"title": "Meeting Agenda", "content": "Review Q4 roadmaps"}'
  ```

#### 2. `list_notes`
Retrieves all stored notes in chronological order.
* Arguments: None (`{}`)
* Example:
  ```bash
  python run_tool.py list_notes '{}'
  ```

#### 3. `search_notes`
Searches stored notes by keyword across titles and content.
* Arguments:
  * `query` (string, required): Keyword or phrase to search for.
* Example:
  ```bash
  python run_tool.py search_notes '{"query": "roadmap"}'
  ```

#### 4. `open_app`
Launches an allowlisted desktop application safely without shell execution.
* Arguments:
  * `app` (string, required): Name of allowlisted application (e.g. `notepad`, `calc`, `explorer`, `terminal`, `code`).
* Example:
  ```bash
  python run_tool.py open_app '{"app": "notepad"}'
  ```

#### 5. `get_time`
Returns current system date, time, and timezone in ISO 8601 format.
* Arguments: None (`{}`)
* Example:
  ```bash
  python run_tool.py get_time '{}'
  ```

#### 6. `web_search`
Searches DuckDuckGo without any API key and returns top 3 relevant results with snippets and URLs.
* Arguments:
  * `query` (string, required): Search query.
* Example:
  ```bash
  python run_tool.py web_search '{"query": "Python 3.12 release notes"}'
  ```

## Requirements
- Python 3.10 or higher (uses standard library `sqlite3`, `subprocess`, `urllib`).
- Local Ollama running if querying offline LLMs (recommended model: `qwen2.5:1.5b`).
- Windows 10/11 for Windows desktop app integrations.
