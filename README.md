# Tasker AI Helper <-> IDE MCP Bridge

Connects Tasker 6.8.0-beta's internal AI Helper tools directly to VS Code / Cursor / Antigravity / any MCP IDE using Tasker's **Custom Provider** feature—with no external LLM API key needed.

## Files
- `tasker_bridge_server.py` — Runs the OpenAI-compatible Custom Provider (`/v1/models`, `/v1/chat/completions`) + HTTP MCP (`/mcp`) + bridge control API (`/bridge/*`).
- `tasker_mcp_stdio.py` — Stdio MCP wrapper for IDEs (auto-starts `tasker_bridge_server.py` if needed).
- `start_bridge.ps1` — Sets up `adb reverse tcp:8765 tcp:8765` and starts the bridge server.
- `start_bridge.bat` — Windows batch launcher (double-click or run `.\start_bridge.bat`) that bypasses PowerShell execution-policy restrictions.
- `skills/tasker-mcp/SKILL.md` — Agent skill with workflow rules and Tasker MCP best practices.

## Quick Setup

### 1. Start the Bridge + ADB Tunnel
Double-click `start_bridge.bat` or run:
```powershell
.\start_bridge.bat
```
*(Or with a custom device/port: `.\start_bridge.bat 192.168.1.4:5555 8765`, or via PowerShell: `powershell -ExecutionPolicy Bypass -File C:\Users\Sohan\Downloads\Tasker\tasker-mcp-bridge\start_bridge.ps1 -Device 192.168.1.4:5555`.)*

### 2. Configure Tasker Custom Provider (on phone)
In Tasker 6.8.0-beta:
1. Open the **AI Helper** bubble -> **Settings** -> **Custom Providers** -> **Add**.
2. Set:
   - **API Style:** `OpenAI Chat Completions`
   - **Base URL:** `http://127.0.0.1:8765/v1` (over ADB tunnel; or `http://192.168.1.2:8765/v1` over LAN)
   - **API Key:** `local-mcp`
   - **Model Support -> Tools:** `ON`
3. Fetch / select model **`tasker-mcp-bridge`** and set it as your active AI Helper model.

### 3. Add MCP Server to VS Code (`.vscode/mcp.json`) or Your IDE
```json
{
  "servers": {
    "tasker-bridge": {
      "type": "stdio",
      "command": "python",
      "args": [
        "C:\\Users\\Sohan\\Downloads\\Tasker\\tasker-mcp-bridge\\tasker_mcp_stdio.py"
      ]
    }
  }
}
```
*(Or connect via Streamable HTTP MCP to `http://127.0.0.1:8765/mcp` if your IDE prefers HTTP.)*

### 4. Use It
1. Open the AI Helper bubble inside Tasker on your phone and send `"connect"` (or your request).
2. Tasker connects to the bridge and exposes all of its built-in AI Helper tools (`list_items`, `get_item`, `add_actions`, `create_profile`, `scene_layout`, etc.).
3. In your IDE chat, ask your IDE's AI to inspect or edit Tasker (it will call `tasker_status` / `tasker_call_tool` or the native Tasker tools directly).
4. When done with a batch of edits, call `tasker_finish_turn` (or let the IDE respond) to show a summary in Tasker's bubble.
