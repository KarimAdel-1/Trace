<#
.SYNOPSIS
  Boot the Trace QNX 8.0 image in QEMU x86_64 and expose trace-agent on 127.0.0.1:7878.

.DESCRIPTION
  Uses QEMU user-mode networking (no admin rights, no bridge): the guest is 10.0.2.15 and
  host port 7878 is forwarded to the agent. The serial console is this terminal (interactive
  ksh on the target), or a log file with -Headless.

  Then, on the host:   trace doctor --target 127.0.0.1:7878
                       trace run priority_inversion --target 127.0.0.1:7878

  QEMU runs the guest in software emulation (TCG): timings are emulated, not hardware numbers.
  WHPX acceleration does not work with this image (QNX startup reports "LAPIC Timer not
  supported ... No system clock"), and -icount makes timing far worse, so neither is used.

.PARAMETER Headless
  Run in the background (minimized window, high priority), writing the serial console to
  target\qemu\out\serial.log.
.PARAMETER Port
  Host port to forward to the agent (default 7878).
.PARAMETER Cpus
  Virtual CPUs (default 2). Keep 2: with 1 vCPU, TCG is too slow and even the nominal scenario
  misses deadlines, because the agent's drain thread competes for the only CPU.
.PARAMETER MemoryMB
  Guest RAM in MB (default 1024). Kernel traces go to /dev/shmem, about 40 MB per 5 s run.
.PARAMETER Qemu
  Path to qemu-system-x86_64.exe (default: C:\Program Files\qemu, or $env:QEMU).
#>
param(
    [switch]$Headless,
    [int]$Port = 7878,
    [int]$Cpus = 2,
    [int]$MemoryMB = 1024,
    [string]$Qemu = $(if ($env:QEMU) { $env:QEMU } else { 'C:\Program Files\qemu\qemu-system-x86_64.exe' })
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$out  = Join-Path $here 'out'
$ifs  = Join-Path $out 'trace-x86_64.ifs'
if (-not (Test-Path $ifs))  { throw "Boot image not found. Run target\qemu\build-image.ps1 first." }
if (-not (Test-Path $Qemu)) { throw "QEMU not found at $Qemu. Install it (winget install SoftwareFreedomConservancy.QEMU) or pass -Qemu." }

$qargs = @(
    '-machine', 'q35', '-cpu', 'max', '-smp', "$Cpus", '-m', "$MemoryMB",
    '-kernel', $ifs,
    '-netdev', "user,id=net0,hostfwd=tcp:127.0.0.1:$Port-10.0.2.15:7878",
    '-device', 'virtio-net-pci,netdev=net0',
    '-display', 'none', '-no-reboot'
)
if ($Headless) {
    $log = Join-Path $out 'serial.log'
    $pidFile = Join-Path $out 'qemu.pid'
    Remove-Item $log, $pidFile -ErrorAction SilentlyContinue
    $qargs += @('-serial', "file:$log", '-pidfile', $pidFile)
    $p = Start-Process -FilePath $Qemu -ArgumentList $qargs -WindowStyle Minimized -PassThru
    $p.PriorityClass = 'High'
    # Windows 11 coarsens the timers of a process without a visible window, which stalls the guest
    # for 5-20 ms at a time and makes the timing scenarios fail at random. Opt QEMU out of that
    # (PROCESS_POWER_THROTTLING_IGNORE_TIMER_RESOLUTION) and of CPU throttling (..._EXECUTION_SPEED).
    Add-Type -Namespace TraceQemu -Name Power -MemberDefinition @'
[DllImport("kernel32.dll", SetLastError = true)]
public static extern bool SetProcessInformation(IntPtr process, int infoClass, uint[] info, int size);
'@
    if (-not [TraceQemu.Power]::SetProcessInformation($p.Handle, 4, [uint32[]](1, 5, 0), 12)) {
        Write-Warning "Could not turn off timer throttling for QEMU; timings may be noisy."
    }
    Write-Host "QEMU started (pid $($p.Id)); serial console -> $log; agent -> 127.0.0.1:$Port"
    Write-Host "Stop it with: Stop-Process -Id $($p.Id)"
} else {
    $qargs += @('-serial', 'mon:stdio')
    Write-Host "Booting Trace QNX 8.0 target. Agent -> 127.0.0.1:$Port. Quit QEMU with Ctrl-A then X."
    & $Qemu @qargs
}
