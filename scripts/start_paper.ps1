param([switch]$Smoke, [switch]$TraderSmoke)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Workspace virtualenv missing: .venv\Scripts\python.exe' }
$checkArgs = @('-m', 'scripts.preflight')
if ($Smoke) { $checkArgs += '--smoke' }
if ($TraderSmoke) { $checkArgs += '--trader-smoke' }
& $python @checkArgs
if ($LASTEXITCODE -ne 0) { throw 'Paper preflight failed; desk was not started.' }
Write-Host 'If using interactive trader, open Claude Code in this folder and run /loop 1m /desk-round.'
$logDir = Join-Path $root 'data\logs'
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$log = Join-Path $logDir ('paper-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
Write-Host "Starting paper desk in foreground; log: $log"
$oldPreference = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
& $python -u -m scripts.run_desk 2>&1 | Tee-Object -FilePath $log
$code = $LASTEXITCODE
$ErrorActionPreference = $oldPreference
exit $code
