<#
.SYNOPSIS
  Build and run the host unit tests for the OS-independent target-side code
  (common/keel_ring.h, agent/kst.c, agent/kidx.c, agent/jsonw.c) with zig cc.
#>
$ErrorActionPreference = 'Stop'
$target = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)

$zig = (Get-Command zig -ErrorAction SilentlyContinue).Source
if (-not $zig) {
    $pkgs = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    $hit = Get-ChildItem $pkgs -Recurse -Filter zig.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($hit) { $zig = $hit.FullName }
}
if (-not $zig) { Write-Error 'zig not found (winget install zig.zig)'; exit 2 }

$out = Join-Path ([IO.Path]::GetTempPath()) 'keel_target_tests'
New-Item -ItemType Directory -Force $out | Out-Null
$exe = Join-Path $out ('test_agent' + $(if ($env:OS -eq 'Windows_NT') { '.exe' } else { '' }))

$srcs = @(
    "$PSScriptRoot\test_agent.c",
    "$target\agent\kst.c",
    "$target\agent\kidx.c",
    "$target\agent\jsonw.c"
)
$flags = @('cc', '-std=gnu11', '-O2', '-g', '-Wall', '-Wextra', '-Wno-unused-parameter',
           "-I$target\agent", "-I$target\engine\include", "-I$target\common", '-o', $exe)

$ErrorActionPreference = 'Continue'
& $zig @flags @srcs 2>&1 | ForEach-Object { "$_" }
$build = $LASTEXITCODE
$ErrorActionPreference = 'Stop'
if ($build -ne 0) { Write-Host 'build failed' -ForegroundColor Red; exit 1 }

& $exe
$rc = $LASTEXITCODE
if ($rc -eq 0) { Write-Host 'PASS' -ForegroundColor Green } else { Write-Host 'FAIL' -ForegroundColor Red }
exit $rc
