param(
    [string]$Device = "",
    [int]$Port = 8765
)

$ErrorActionPreference = "Continue"

$AdbReady = $false
$AdbCmd = Get-Command adb -ErrorAction SilentlyContinue
if ($AdbCmd) {
    if (-not $Device) {
        $Connected = @(
            adb devices 2>$null |
                Select-String '^\s*(\S+)\s+device\s*$' |
                ForEach-Object { $_.Matches[0].Groups[1].Value }
        )
        if ($Connected.Count -gt 0) {
            $Device = $Connected[0]
        }
    }

    if ($Device) {
        Write-Host "Setting up adb reverse tcp:$Port -> tcp:$Port on $Device ..."
        adb -s $Device reverse "tcp:$Port" "tcp:$Port"
        if ($LASTEXITCODE -eq 0) {
            $AdbReady = $true
            adb -s $Device reverse --list
        }
    } else {
        Write-Host "[adb] No ADB device connected - skipping adb reverse (LAN mode)."
    }
} else {
    Write-Host "[adb] adb not found in PATH - skipping adb reverse (LAN mode)."
}

$LanIps = @(
    Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notlike "127.*" -and
            $_.IPAddress -notlike "169.254.*" -and
            $_.AddressState -eq "Preferred"
        } |
        Select-Object -ExpandProperty IPAddress -Unique
)

Write-Host ""
Write-Host "In Tasker -> AI Helper -> Settings -> Custom Providers -> Add:"
Write-Host "  Style:     OpenAI Chat Completions"
if ($LanIps.Count -gt 0) {
    foreach ($Ip in $LanIps) {
        Write-Host "  Base URL:  http://${Ip}:$Port/v1  (LAN)"
    }
} else {
    Write-Host "  Base URL:  http://<YOUR_PC_IP>:$Port/v1  (LAN)"
}
if ($AdbReady) {
    Write-Host "  Base URL:  http://127.0.0.1:$Port/v1  (ADB)"
}
Write-Host "  API Key:   local-mcp"
Write-Host "  Tools:     ON"
Write-Host "  Model:     tasker-mcp-bridge"
Write-Host ""
Write-Host "Starting Tasker MCP Bridge Server on port $Port ..."
python "$PSScriptRoot\tasker_bridge_server.py" --port $Port
