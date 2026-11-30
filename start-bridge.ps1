# Start the bridge: the Claude worker and the OpenAI tunnel client, both hidden. Safe to run twice.
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
. "$root\find-python.ps1"
$py = Get-BridgePython -Root $root
$pyw = Get-BridgePython -Root $root -Windowless
if (Test-Path "$root\state\STOP") {
    Write-Host "The bridge is emergency-stopped. To allow it again: & '$py' -I '$root\bridge\ctl.py' clear-stop"
    exit 1
}
if (-not (Test-Path "$root\state\tunnel\claude-bridge.yaml")) {
    Write-Host "No tunnel profile yet. Run .\setup-tunnel.ps1 -TunnelId tunnel_... first."
    exit 1
}
# Worker: a lock file keeps it to one instance, so a second start just exits.
Start-Process -FilePath $pyw -ArgumentList '-I', "`"$root\bridge\worker.py`"" -WorkingDirectory $root -WindowStyle Hidden
$tunnel = Get-Process tunnel-client -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq "$root\bin\tunnel-client.exe" }
if (-not $tunnel) {
    Start-Process -FilePath "$root\bin\tunnel-client.exe" -WorkingDirectory $root -WindowStyle Hidden -ArgumentList `
        'run', '--profile', 'claude-bridge', '--profile-dir', "`"$root\state\tunnel`"", '--log.file', "`"$root\state\tunnel.log`""
}
Start-Sleep -Seconds 6
try {
    $r = Invoke-WebRequest 'http://127.0.0.1:8765/readyz' -UseBasicParsing -TimeoutSec 5
    Write-Host "Bridge running. Tunnel ready ($($r.StatusCode)). Admin UI: http://127.0.0.1:8765/ui"
} catch {
    Write-Host "Worker started, but the tunnel isn't ready yet. Check http://127.0.0.1:8765/ui or state\tunnel.log"
}
