[CmdletBinding()]
param(
    [string]$Python = 'D:\AI\BionicTools\.venv\Scripts\python.exe',
    [string]$Project,
    [switch]$NoBrowser
)

$ErrorActionPreference = 'Stop'
$app = Join-Path $PSScriptRoot 'src\qwen_pro.py'
$engine = Join-Path $PSScriptRoot 'QwenDevStudio-v04\engine.py'
foreach ($file in @($Python, $app, $engine)) {
    if (-not (Test-Path -LiteralPath $file -PathType Leaf)) {
        throw "Missing required file: $file"
    }
}
Push-Location -LiteralPath (Split-Path -Parent $app)
try {
    $appArgs = @()
    if ($Project) { $appArgs += @('--project', (Resolve-Path -LiteralPath $Project).Path) }
    if ($NoBrowser) { $appArgs += '--no-browser' }
    & $Python -u $app @appArgs
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
