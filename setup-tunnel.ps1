# One-time: create the tunnel-client profile for the bridge, then check it.
# Usage: .\setup-tunnel.ps1 -TunnelId tunnel_xxxxxxxx
# Needs the runtime key file from the README (step 3). This script never reads or prints the key.
param([Parameter(Mandatory = $true)][string]$TunnelId)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$tc = "$root\bin\tunnel-client.exe"
. "$root\find-python.ps1"
$py = Get-BridgePython -Root $root
$keyFile = "$env:USERPROFILE\.config\tunnel-client\runtime.key"
if (-not (Test-Path $keyFile)) { throw "Missing $keyFile. Save the runtime API key first (README step 3)." }
# tunnel-client splits its command on spaces and treats \ as an escape, so use the 8.3 short path with / slashes.
$fso = New-Object -ComObject Scripting.FileSystemObject
$short = $fso.GetFolder($root).ShortPath
if ($py -match ' ') { $py = $fso.GetFile($py).ShortPath }
if ($TunnelId -notmatch '^tunnel_[A-Za-z0-9]+$') { throw "That doesn't look like a tunnel ID (tunnel_...)." }
& $tc init --sample sample_mcp_stdio_local --profile claude-bridge --profile-dir "$root\state\tunnel" `
    --tunnel-id $TunnelId --control-plane-api-key-ref "file:$keyFile" `
    --health-listen-addr 127.0.0.1:8765 `
    --mcp-command "$($py -replace '\\','/') -I $($short -replace '\\','/')/bridge/mcp_server.py" --force
& $tc doctor --profile claude-bridge --profile-dir "$root\state\tunnel" --explain
