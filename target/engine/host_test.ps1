<#
.SYNOPSIS
  Build and run the libtrace-engine unit tests on the host with zig cc.

.DESCRIPTION
  The engine is pure C99 (no OS calls), so the same sources that run inside trace-agent on
  QNX are compiled and tested here:

    1. strict build   -std=c99 -Wall -Wextra -Werror -pedantic -O2, run the test suite
    2. UBSan build    same flags plus -fsanitize=undefined (trap-free, reports and aborts),
                      run the test suite again
    3. kct-check      build the KCT validator CLI and smoke-test it on tests/data
    4. fuzz           tests/fuzz/fuzz_engine.c, seeded (reproducible), under UBSan when
                      available, with guard pages behind every input buffer

  Exit code 0 iff every build succeeds and every check passes.

.PARAMETER OutDir
  Where binaries go (default: <temp>/trc_engine_tests). kct-check ends up there too.

.PARAMETER NoSanitize
  Skip the UBSan build (e.g. on a host where zig's sanitizer runtime is unavailable).

.PARAMETER FuzzIterations
  Iterations of the fuzz harness (default 20000, about 15 s; 0 skips it). A long run:
  -FuzzIterations 300000, or run <OutDir>\fuzz_engine.exe <iterations> <seed> directly.
#>
param(
    [string]$OutDir = (Join-Path ([IO.Path]::GetTempPath()) 'trc_engine_tests'),
    [switch]$NoSanitize,
    [int]$FuzzIterations = 20000
)
$ErrorActionPreference = 'Stop'
$engine = $PSScriptRoot

function Find-Zig {
    $cmd = Get-Command zig -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $pkgs = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path $pkgs) {
        $hit = Get-ChildItem $pkgs -Recurse -Filter zig.exe -ErrorAction SilentlyContinue |
               Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

# Run zig cc; returns $true on success. Compiler output goes to the host, not the pipeline:
# as pipeline output it became part of the return value, and a non-empty array is truthy, so
# a failed build that printed diagnostics passed as a success and hid them.
function Invoke-ZigCc([string[]]$ccArgs) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & $script:zig cc @ccArgs 2>&1 | ForEach-Object { Write-Host "$_" }
    $ok = ($LASTEXITCODE -eq 0)
    $ErrorActionPreference = $saved
    return $ok
}

function Step([string]$text) { Write-Host "==> $text" -ForegroundColor Cyan }
function Fail([string]$text) { Write-Host "FAILED: $text" -ForegroundColor Red; exit 1 }

$script:zig = Find-Zig
if (-not $script:zig) { Write-Error 'zig not found (winget install zig.zig)'; exit 2 }
New-Item -ItemType Directory -Force $OutDir | Out-Null
$ext = if ($env:OS -eq 'Windows_NT') { '.exe' } else { '' }

$engineSrcs = @(Get-ChildItem "$engine\src\*.c" | ForEach-Object FullName)
$testSrcs = @(Get-ChildItem "$engine\tests\*.c" | Where-Object Name -ne 'kct_check.c' |
              ForEach-Object FullName)
$common = @('-std=c99', '-Wall', '-Wextra', '-Werror', '-pedantic',
            "-I$engine\include", "-I$engine\src")

# 1. strict build + run
Step "strict build (zig $(& $script:zig version))"
$exe = Join-Path $OutDir "test_engine$ext"
if (-not (Invoke-ZigCc ($common + @('-O2', '-o', $exe) + $engineSrcs + $testSrcs))) { Fail 'strict build' }
& $exe
if ($LASTEXITCODE -ne 0) { Fail 'unit tests (strict build)' }

# 2. UBSan build + run
if (-not $NoSanitize) {
    Step 'UBSan build (-fsanitize=undefined)'
    $ubExe = Join-Path $OutDir "test_engine_ubsan$ext"
    $ub = $common + @('-O1', '-g', '-fsanitize=undefined', '-fno-sanitize-trap=undefined',
                      '-fno-sanitize-recover=undefined', '-o', $ubExe)
    if (-not (Invoke-ZigCc ($ub + $engineSrcs + $testSrcs))) { Fail 'UBSan build' }
    & $ubExe | Select-Object -Last 1
    if ($LASTEXITCODE -ne 0) { Fail 'unit tests (UBSan build)' }
}

# 3. kct-check CLI
Step 'kct-check'
$kc = Join-Path $OutDir "kct-check$ext"
if (-not (Invoke-ZigCc ($common + @('-O2', '-o', $kc) + $engineSrcs + @("$engine\tests\kct_check.c")))) {
    Fail 'kct-check build'
}
& $kc -v "$engine\tests\data\brake_by_wire.kct"
if ($LASTEXITCODE -ne 0) { Fail 'kct-check rejected a valid bundle' }
$saved = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
$msg = & $kc "$engine\tests\data\bad_field_type.kct" 2>&1 | ForEach-Object { "$_" }
$badRc = $LASTEXITCODE
$ErrorActionPreference = $saved
if ($badRc -ne 1 -or ("$msg" -notmatch "line 6: unknown field type 'u24'")) {
    Fail "kct-check on an invalid bundle: exit $badRc, output: $msg"
}
Write-Host "kct-check correctly rejected bad_field_type.kct: $msg"

# 4. fuzz harness (own main(); links test_util.c for the JSON validator)
if ($FuzzIterations -gt 0) {
    Step "fuzz ($FuzzIterations iterations)"
    $fz = Join-Path $OutDir "fuzz_engine$ext"
    $fuzzFlags = if ($NoSanitize) { @('-O2') } else {
        @('-O1', '-g', '-fsanitize=undefined', '-fno-sanitize-trap=undefined',
          '-fno-sanitize-recover=undefined')
    }
    if (-not (Invoke-ZigCc ($common + $fuzzFlags + @('-o', $fz) + $engineSrcs +
                            @("$engine\tests\test_util.c", "$engine\tests\fuzz\fuzz_engine.c")))) {
        Fail 'fuzz build'
    }
    & $fz $FuzzIterations
    if ($LASTEXITCODE -ne 0) { Fail 'fuzz harness' }
}

Write-Host "ALL ENGINE CHECKS PASSED  (kct-check: $kc)" -ForegroundColor Green
exit 0
