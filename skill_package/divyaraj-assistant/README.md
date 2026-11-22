# Divyaraj Assistant Skill

An AI Agent Skill that enables voice-first desktop automation, local SQLite note management, application launching, and web search on Windows.

## Overview
- **Name**: `divyaraj-assistant`
- **Category**: Desktop Automation & Personal Productivity
- **Price**: $15.00
- **Supported Agents**: Claude Code, Cursor, Codex, Antigravity

## Features
- **Local SQLite Notes**: Create, list, and search persistent notes without cloud dependency.
- **Safe App Launcher**: Launch allowlisted applications (Notepad, Calculator, Terminal, VS Code, Explorer).
- **System Information**: Real-time timezone and clock reporting.
- **Free Web Search**: DuckDuckGo search integration requiring zero API keys.
- **Ollama Integration**: Compatible with local Ollama LLMs (e.g., `qwen2.5:1.5b`).

## Structure
- `SKILL.md`: Main instructions and tool specifications for AI agents.
- `run_tool.py`: Executable CLI tool runner.
