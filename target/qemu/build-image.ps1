<#
.SYNOPSIS
  Build the Trace QNX 8.0 boot image for QEMU x86_64 (target/qemu/out/trace-x86_64.ifs).

.DESCRIPTION
  1. Builds the target binaries with qcc (make -C target x86_64).
  2. Runs mkifs from QNX SDP 8.0 on trace-x86_64.build: a RAM-only QNX 8.0 image (about 16 MB)
     that boots straight into trace-agent on TCP 7878. Boot it with run-qemu.ps1.

  Requires QNX SDP 8.0. The SDP location defaults to $env:USERPROFILE\qnx800 and can be
  overridden with -Sdp or the QNX_SDP environment variable.

.PARAMETER Add
  Programs to put in the image as well, for testing your own code: they appear in /proc/boot
  under their file names. Use a comma between paths.

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File target\qemu\build-image.ps1
.EXAMPLE
  powershell -ExecutionPolicy Bypass -Command "target\qemu\build-image.ps1 -Add C:\work\my_server,C:\work\my_client"
#>
param(
    [string[]]$Add = @(),
    [string]$Sdp = $(if ($env:QNX_SDP) { $env:QNX_SDP } else { Join-Path $env:USERPROFILE 'qnx800' })
)
$ErrorActionPreference = 'Stop'

$here   = Split-Path -Parent $MyInvocation.MyCommand.Path
$target = Split-Path -Parent $here
$out    = Join-Path $here 'out'
$envBat = Join-Path $Sdp 'qnxsdp-env.bat'
if (-not (Test-Path $envBat)) { throw "QNX SDP 8.0 not found at $Sdp (qnxsdp-env.bat missing). Pass -Sdp <path>." }
New-Item -ItemType Directory -Force $out | Out-Null

$qt   = Join-Path $Sdp 'target\qnx\x86_64'
$bin  = Join-Path $target 'build\x86_64'
$search = @($bin, "$qt\boot\sys", "$qt\sbin", "$qt\usr\sbin", "$qt\bin", "$qt\usr\bin",
            "$qt\lib", "$qt\usr\lib", "$qt\lib\dll", "$qt\lib\dll\pci") -join ';'
$ifs   = Join-Path $out 'trace-x86_64.ifs'
$build = Join-Path $here 'trace-x86_64.build'

Write-Host "==> Building target binaries (qcc, x86_64)"
cmd /c "call `"$envBat`" >nul && make -C `"$target`" build-x86_64"
if ($LASTEXITCODE -ne 0) { throw "make failed ($LASTEXITCODE)" }

if ($Add) {
    $extra = foreach ($p in $Add) {
        $f = Get-Item -LiteralPath $p
        Write-Host "==> Adding $($f.Name)"
        '[perms=0755] "/proc/boot/{0}"="{1}"' -f $f.Name, $f.FullName.Replace('\', '/')
    }
    $custom = Join-Path $out 'custom.build'
    [IO.File]::WriteAllText($custom, (@([IO.File]::ReadAllText($build)) + $extra -join "`n") + "`n")
    $build = $custom
}

Write-Host "==> Building boot image with mkifs"
# mkifs drops debug symbol files (*.sym) in the working directory: run it inside out\.
cmd /c "call `"$envBat`" >nul && cd /d `"$out`" && set MKIFS_PATH=$search&& mkifs -v `"$build`" `"$ifs`""
if ($LASTEXITCODE -ne 0) { throw "mkifs failed ($LASTEXITCODE). If QEMU is running from this image, stop it and build again." }
Write-Host "==> $ifs ($([math]::Round((Get-Item $ifs).Length / 1MB, 1)) MB)"
