# Divyaraj Assistant

**A local-first, voice-enabled Sci-Fi Command Center and AI personal assistant for Windows.**

Turn your Windows PC into a private AI Command Center that translates natural-language voice and text requests into real desktop actions with zero external cloud subscriptions.

---

### 🚀 Get Divyaraj Assistant

| Platform | Product | Link | Description |
|---|---|---|---|
| **Agensi Marketplace** | **AI Agent Skill** | [**Buy on Agensi ($16)**](https://www.agensi.io/skills/divyaraj-assistant-desktop-automation-ai-core) | Drop-in skill for AI agents with local tools for notes, web search, and Windows control. |
| **Gumroad Store** | **Windows Desktop App** | [**Get on Gumroad ($19)**](https://divyaraj36.gumroad.com/l/arzamz) | Pre-compiled standalone Windows `.exe` application with one-click installer. |

---

![Divyaraj Assistant Command Center](docs/screenshot.png)

## Highlights

- **Sci-Fi Command Center HUD:** High-tech dark-blue/cyan interface with an animated Holographic Arc Reactor, system telemetry, and quick action buttons.
- **100% Local & Private:** Conversational responses and tool calling through local **Ollama** (`qwen2.5:1.5b`). Zero telemetry — no private data ever leaves your computer.
- **Offline Voice Input & Output:** Push-to-talk speech recognition via **Faster-Whisper** and offline speech synthesis using **Piper TTS**.
- **Real-Time Hardware Diagnostics:** Zero-overhead CPU, RAM, and Disk telemetry read directly via native Windows Win32 `kernel32` APIs.
- **Native Windows Automation:** Instant launch control for Windows apps including **Photos** (`ms-photos:`), **Python IDLE**, **Paint**, **Camera**, **Settings**, **File Explorer**, and **Gmail**.
- **Persistent SQLite Memory:** Create, list, search, and recall persistent personal notes across sessions.
- **Safety Approvals:** High-impact or risky operations require explicit Yes/No user approval before execution.
- **Global Hotkey & Tray Integration:** Press **Ctrl+Space** anytime to restore the Command Center and start listening. Minimizes cleanly to the Windows system tray.

---

## Architecture

```mermaid
flowchart TD
    User[User Input: Voice / Text] --> Desktop[Divyaraj Command Center HUD]
    Desktop --> Controller[Worker & Event Queue]
    Controller --> STT[Faster-Whisper STT]
    Controller --> Agent[Agent Brain]
    Agent --> Router[Fast Intent Router <10ms]
    Agent --> Ollama[Local Ollama LLM]
    Router --> Tools[Production Tools]
    Agent --> Safety[Approval Gate]
    Safety --> Tools
    Tools --> Apps[Windows Apps: Photos, IDLE, Explorer]
    Tools --> Notes[SQLite Persistent Memory]
    Tools --> Web[DuckDuckGo Web Search]
    Controller --> TTS[Piper Offline Voice TTS]
    Agent --> Desktop
```

The desktop HUD runs speech recognition, LLM inference, and tool execution inside a background worker thread, keeping the animated interface smooth and responsive.

---

## Quick Start (Run from Source)

### 1. Prerequisites
- **Windows 10 or 11**
- **Python 3.11+** installed
- **Ollama for Windows** installed and running:
  ```powershell
  ollama pull qwen2.5:1.5b
  ```

### 2. Setup Virtual Environment
Clone the repository and install dependencies:
```powershell
git clone https://github.com/divyarajsingh2021-pixel/divyaraj-assistant.git
cd divyaraj-assistant

py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
```

### 3. Launch the Command Center
```powershell
python -m divyaraj --gui
```

To run in lightweight terminal voice mode:
```powershell
python -m divyaraj --voice
```

---

## Testing & Quality

All core features, intent routers, tool registries, and models are thoroughly covered:

```powershell
pytest
```
*103 passing tests covering safety, config, tool execution, STT, and intent routing.*

---

## Commercial Distribution & Links

- **Agensi Skill Package:** [https://www.agensi.io/skills/divyaraj-assistant-desktop-automation-ai-core](https://www.agensi.io/skills/divyaraj-assistant-desktop-automation-ai-core)
- **Gumroad Digital Release:** [https://divyaraj36.gumroad.com/l/arzamz](https://divyaraj36.gumroad.com/l/arzamz)

---

## License

Divyaraj Assistant is released under the [MIT License](LICENSE).
