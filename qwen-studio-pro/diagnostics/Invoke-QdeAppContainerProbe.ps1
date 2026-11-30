param([switch]$Python)
$ErrorActionPreference = 'Stop'
$root = Join-Path $PSScriptRoot ('appcontainer-probe-' + [guid]::NewGuid().ToString('N'))
$exe = Join-Path $root 'probe.exe'
$source = Join-Path $PSScriptRoot 'qde1_appcontainer_probe.cs'
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
New-Item -ItemType Directory -Path $root | Out-Null
try {
    if ($Python) {
        $runtime = Join-Path $root 'python-fixture'
        New-Item -ItemType Directory -Path $runtime | Out-Null
        $pythonExe = (Get-Command python.exe).Source
        $fixture = Join-Path $PSScriptRoot 'qde1_python_runner_fixture.py'
        & $pythonExe -I -S -B -c @'
import pathlib, shutil, sys, zipfile
source, target = pathlib.Path(sys.base_prefix), pathlib.Path(sys.argv[1])
for path in source.glob('*.dll'):
    shutil.copyfile(path, target / path.name)
for path in (source / 'DLLs').glob('*.pyd'):
    shutil.copyfile(path, target / path.name)
shutil.copyfile(sys.executable, target / 'python.exe')
shutil.copyfile(sys.argv[2], target / 'qde_probe.py')
stdlib = source / 'Lib'
archive = target / ('python%d%d.zip' % sys.version_info[:2])
with zipfile.ZipFile(archive, 'w', zipfile.ZIP_STORED) as package:
    for path in stdlib.rglob('*.py'):
        relative = path.relative_to(stdlib)
        if relative.parts[0] != 'site-packages':
            package.write(path, relative.as_posix())
(target / ('python%d%d._pth' % sys.version_info[:2])).write_text(archive.name + '\n.\n', encoding='ascii')
'@ $runtime $fixture
        if ($LASTEXITCODE -ne 0) { throw 'Could not assemble the local Python diagnostic runtime.' }
        $env:QDE_FIXED_PROBE_RUNTIME = $runtime
    }
    & $compiler /nologo /target:winexe /platform:x64 /out:$exe $source
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    $output = Join-Path $root 'stdout.txt'
    $errors = Join-Path $root 'stderr.txt'
    $process = Start-Process -FilePath $exe -RedirectStandardOutput $output -RedirectStandardError $errors -WindowStyle Hidden -Wait -PassThru
    $probeExit = $process.ExitCode
    Get-Content -LiteralPath $output,$errors
} finally {
    if ($Python) {
        Remove-Item Env:QDE_FIXED_PROBE_RUNTIME -ErrorAction SilentlyContinue
        if (Test-Path -LiteralPath $runtime) {
            Get-ChildItem -LiteralPath $runtime -File | Remove-Item
            Remove-Item -LiteralPath $runtime
        }
    }
    if (Test-Path -LiteralPath $exe) { Remove-Item -LiteralPath $exe }
    foreach ($file in 'stdout.txt','stderr.txt') {
        $captured = Join-Path $root $file
        if (Test-Path -LiteralPath $captured) { Remove-Item -LiteralPath $captured }
    }
    Remove-Item -LiteralPath $root
}
exit $probeExit
