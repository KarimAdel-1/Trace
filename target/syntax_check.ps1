<#
.SYNOPSIS
  Host-side syntax check of the QNX-only Keel sources (agent, shim, demo).

.DESCRIPTION
  Compiles every source with `zig cc` against the stub headers in target/compat (NOT QNX headers,
  see target/compat/README.md) plus zig's bundled musl for POSIX. This catches typos,
  type errors and missing includes before QNX SDP 8.0 is available. It proves nothing about
  QNX behaviour; real builds use qcc via target/Makefile.

  Exit code 0 when every file passes with no warnings (or with warnings unless -Strict).

.PARAMETER Strict
  Treat warnings as errors.
#>
param([switch]$Strict)

$ErrorActionPreference = 'Stop'
$target = $PSScriptRoot

function Find-Zig {
    $cmd = Get-Command zig -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $pkgs = Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'
    if (Test-Path $pkgs) {
        $hit = Get-ChildItem $pkgs -Recurse -Filter zig.exe -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($hit) { return $hit.FullName }
    }
    return $null
}

$zig = Find-Zig
if (-not $zig) {
    Write-Error 'zig not found (winget install zig.zig)'
    exit 2
}

# zig 0.17's `cc -fsyntax-only` still tries to move an output object out of its cache and
# fails, so compile each file to a throwaway object instead. That is a superset of a syntax
# check (it also runs semantic analysis and codegen) and the objects are deleted afterwards.
$scratch = Join-Path ([IO.Path]::GetTempPath()) ('keel_syntax_' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force $scratch | Out-Null

$common = @(
    'cc', '-c', '-std=gnu11', '-target', 'x86_64-linux-musl',
    '-Wall', '-Wextra', '-Wno-unused-parameter', '-Wno-unused-command-line-argument',
    '-D_QNX_SOURCE',
    "-I$target\compat", "-I$target\engine\include", "-I$target\common"
)
if ($Strict) { $common += '-Werror' }

$groups = [ordered]@{
    'agent' = @(Get-ChildItem "$target\agent\*.c" | Sort-Object Name)
    'shim'  = @(Get-ChildItem "$target\shim\*.c" | Sort-Object Name)
    # Same shim sources in static-probe mode (libkeel-probe.a).
    'probe' = @(Get-ChildItem "$target\shim\*.c" | Sort-Object Name)
    'demo'  = @(Get-ChildItem "$target\demo\*.c" | Sort-Object Name)
    # Demos again with keel_probe.h force-included: proves the redirect macros compile
    # against real call sites.
    'probe-consumer' = @(Get-ChildItem "$target\demo\*.c" | Sort-Object Name)
}

$failed = 0
$warned = 0
foreach ($g in $groups.Keys) {
    foreach ($f in $groups[$g]) {
        $extra = @()
        if ($g -eq 'shim') { $extra += '-fPIC', '-fvisibility=hidden' }
        if ($g -eq 'probe') { $extra += '-DKEEL_PROBE_STATIC' }
        if ($g -eq 'probe-consumer') { $extra += '-include', "$target\shim\keel_probe.h" }
        # zig reports diagnostics on stderr; collect them without PowerShell treating
        # native stderr as a terminating error.
        $ErrorActionPreference = 'Continue'
        $obj = Join-Path $scratch ($g + '_' + $f.BaseName + '.o')
        $out = & $zig @common @extra $f.FullName -o $obj 2>&1 | ForEach-Object { "$_" } | Out-String
        $ErrorActionPreference = 'Stop'
        $rel = $f.FullName.Substring($target.Length + 1)
        if ($g -like 'probe*') { $rel = "$rel [$g]" }
        if ($LASTEXITCODE -ne 0) {
            Write-Host "FAIL  $rel" -ForegroundColor Red
            Write-Host $out
            $failed++
        } elseif ($out.Trim().Length -gt 0) {
            Write-Host "WARN  $rel" -ForegroundColor Yellow
            Write-Host $out
            $warned++
        } else {
            Write-Host "ok    $rel"
        }
    }
}

Remove-Item -Recurse -Force $scratch -ErrorAction SilentlyContinue

Write-Host ''
if ($failed -gt 0) {
    Write-Host "$failed file(s) failed, $warned with warnings" -ForegroundColor Red
    exit 1
}
Write-Host "all files passed ($warned with warnings)" -ForegroundColor Green
exit 0
