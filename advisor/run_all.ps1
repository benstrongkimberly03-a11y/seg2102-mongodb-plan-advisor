# Runs every live part of the advisor work on the Windows PC, in order.
# Start it from the repository folder with:
#   powershell -ExecutionPolicy Bypass -File advisor\run_all.ps1
# A full record of the console is saved to results\advisor_run_transcript.txt

$ErrorActionPreference = "Stop"
$P = Split-Path -Parent $PSScriptRoot
Set-Location $P
$PY = "$P\venv\Scripts\python.exe"
New-Item -ItemType Directory -Force -Path "$P\results" | Out-Null
Start-Transcript -Path "$P\results\advisor_run_transcript.txt" -Append

function Step($name, $argsList) {
    Write-Host ""
    Write-Host "==================== $name ====================" -ForegroundColor Cyan
    $t = Get-Date
    & $PY @argsList
    if ($LASTEXITCODE -ne 0) { throw "$name failed (exit code $LASTEXITCODE)" }
    Write-Host ("{0} took {1:N1} min" -f $name, ((Get-Date) - $t).TotalMinutes) -ForegroundColor Green
}

Write-Host "Started: $(Get-Date)"
Step "1. Offline advisor evaluation and ablation" @("advisor\offline_eval.py")
Step "2. Live check (cover, both, single)"         @("advisor\live_eval.py")
Step "3. Plan cache and concurrent clients"        @("advisor\cache_concurrency.py")
Step "4. Normal distribution (50x50)"              @("advisor\ext_bench.py", "--dist", "normal")
Step "5. Zipfian distribution (50x50)"             @("advisor\ext_bench.py", "--dist", "zipfian")
Step "6. Uniform, 1,000,000 documents (20x20)"     @("advisor\ext_bench.py", "--dist", "uniform", "--size", "1000000", "--grid", "20")
Write-Host ""
Write-Host "All done: $(Get-Date)" -ForegroundColor Green
Stop-Transcript
