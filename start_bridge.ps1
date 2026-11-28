param(
    [string]$Device = "192.168.1.4:5555",
    [int]$Port = 8765
)

$ErrorActionPreference = "Continue"

Write-Host "Setting up adb reverse tcp:$Port -> tcp:$Port on $Device ..."
adb -s $Device reverse "tcp:$Port" "tcp:$Port"
adb -s $Device reverse --list

Write-Host ""
Write-Host "In Tasker -> AI Helper -> Settings -> Custom Providers -> Add:"
Write-Host "  Style:     OpenAI Chat Completions"
Write-Host "  Base URL:  http://127.0.0.1:$Port/v1"
Write-Host "  API Key:   local-mcp"
Write-Host "  Tools:     ON"
Write-Host "  Model:     tasker-mcp-bridge"
Write-Host ""
Write-Host "Starting Tasker MCP Bridge Server on port $Port ..."
python "$PSScriptRoot\tasker_bridge_server.py" --port $Port
