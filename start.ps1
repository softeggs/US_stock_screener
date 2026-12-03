$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$backend = Join-Path $root 'backend'
$frontend = Join-Path $root 'frontend'
$venv = Join-Path $backend '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$npm = (Get-Command npm.cmd -ErrorAction Stop).Source

if (-not (Test-Path $python)) {
    if (Get-Command py.exe -ErrorAction SilentlyContinue) {
        & py.exe -3.12 -m venv $venv
    } else {
        $systemPython = (Get-Command python.exe -ErrorAction Stop).Source
        & $systemPython -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'
        if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 is required.' }
        & $systemPython -m venv $venv
    }
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create the Python 3.12 virtual environment.' }
}

& $python -m pip install -r (Join-Path $backend 'requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'Failed to install backend dependencies.' }
if (-not (Test-Path (Join-Path $frontend 'node_modules\.bin\vite.cmd'))) {
    Push-Location $frontend
    try {
        & $npm install
        if ($LASTEXITCODE -ne 0) { throw 'npm install failed.' }
    } finally { Pop-Location }
}

function Wait-Http([string]$Url, [System.Diagnostics.Process]$Process) {
    for ($i = 0; $i -lt 30; $i++) {
        if ($Process.HasExited) { throw "Server exited before responding: $Url" }
        try {
            $response = Invoke-WebRequest -Uri $Url -TimeoutSec 2 -UseBasicParsing
            if ($response.StatusCode -eq 200) { return }
        } catch { Start-Sleep -Milliseconds 500 }
    }
    throw "Server did not respond: $Url"
}

$apiProcess = Start-Process -FilePath $python -ArgumentList '-m uvicorn app.main:app --host 127.0.0.1 --port 8000' -WorkingDirectory $backend -PassThru
$webProcess = $null
try {
    Wait-Http 'http://127.0.0.1:8000/api/health' $apiProcess
    $webProcess = Start-Process -FilePath $env:ComSpec -ArgumentList '/d /c npm run dev' -WorkingDirectory $frontend -PassThru
    # Wait for the dev proxy too, so the browser never loads ahead of the API.
    Wait-Http 'http://127.0.0.1:5173/api/health' $webProcess
    Start-Process 'http://localhost:5173'
    Write-Host 'Started. Close both server windows to stop.'
} catch {
    if ($webProcess -and -not $webProcess.HasExited) { & taskkill.exe /PID $webProcess.Id /T /F | Out-Null }
    if (-not $apiProcess.HasExited) { Stop-Process -Id $apiProcess.Id }
    throw
}
