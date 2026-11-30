# Dot-sourced by the other scripts: finds the Python that runs the bridge.
# Order: config.json "python_exe" -> the py launcher (python.org installs) -> python on PATH (not the Store stub).
function Get-BridgePython {
    param([Parameter(Mandatory = $true)][string]$Root, [switch]$Windowless)
    $py = $null
    $cfgPath = Join-Path $Root 'config.json'
    if (Test-Path $cfgPath) {
        try { $py = (Get-Content $cfgPath -Raw | ConvertFrom-Json).python_exe } catch { $py = $null }
    }
    if (-not $py -and (Get-Command py -ErrorAction SilentlyContinue)) {
        $py = & py -3 -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1
    }
    if (-not $py) {
        $cmd = Get-Command python -ErrorAction SilentlyContinue |
            Where-Object { $_.Source -notlike '*\WindowsApps\*' } | Select-Object -First 1
        if ($cmd) { $py = $cmd.Source }
    }
    if ($py) { $py = "$py".Trim() }
    if (-not $py -or -not (Test-Path $py)) {
        throw "Python 3 not found. Install it from python.org, or set python_exe in config.json."
    }
    if ($Windowless) {
        $w = Join-Path (Split-Path $py) 'pythonw.exe'
        if (Test-Path $w) { return $w }
    }
    return $py
}
