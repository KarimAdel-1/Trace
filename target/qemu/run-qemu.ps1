<#
.SYNOPSIS
  Boot the Trace QNX 8.0 image in QEMU x86_64 and expose trace-agent on 127.0.0.1:7878.

.DESCRIPTION
  Uses QEMU user-mode networking (no admin rights, no bridge): the guest is 10.0.2.15 and
  host port 7878 is forwarded to the agent. The serial console is this terminal (interactive
  ksh on the target), or a log file with -Headless.

  Then, on the host:   trace doctor --target 127.0.0.1:7878
                       trace run priority_inversion --target 127.0.0.1:7878

  Time in the guest counts executed instructions (QEMU -icount, 2 ns each) instead of following
  the PC's clock. If Windows pauses QEMU, QNX does not see it, so the same scenario gives the same
  result on every run. Latencies are still not hardware numbers. -HostClock turns this off.

  WHPX acceleration does not work with this image (QNX startup reports "LAPIC Timer not
  supported ... No system clock").

.PARAMETER Headless
  Run in the background (minimized window, high priority), writing the serial console to
  target\qemu\out\serial.log.
.PARAMETER Port
  Host port to forward to the agent (default 7878).
.PARAMETER Cpus
  Virtual CPUs (default 1; with -HostClock 2, because one emulated CPU is too slow in real time).
.PARAMETER HostClock
  Let guest time follow the PC's clock. Timing is then noisy: in 20 runs the fixed demo scenario
  missed a deadline 4 times because the PC was busy.
.PARAMETER MemoryMB
  Guest RAM in MB (default 1024). Kernel traces go to /dev/shmem, about 40 MB per 5 s run.
.PARAMETER Qemu
  Path to qemu-system-x86_64.exe (default: C:\Program Files\qemu, or $env:QEMU).
#>
param(
    [switch]$Headless,
    [int]$Port = 7878,
    [int]$Cpus = 0,
    [switch]$HostClock,
    [int]$MemoryMB = 1024,
    [string]$Qemu = $(if ($env:QEMU) { $env:QEMU } else { 'C:\Program Files\qemu\qemu-system-x86_64.exe' })
)
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$out  = Join-Path $here 'out'
$ifs  = Join-Path $out 'trace-x86_64.ifs'
if (-not (Test-Path $ifs))  { throw "Boot image not found. Run target\qemu\build-image.ps1 first." }
if (-not (Test-Path $Qemu)) { throw "QEMU not found at $Qemu. Install it (winget install SoftwareFreedomConservancy.QEMU) or pass -Qemu." }

if ($Cpus -le 0) { $Cpus = if ($HostClock) { 2 } else { 1 } }
$qargs = @(
    '-machine', 'q35', '-cpu', 'max', '-smp', "$Cpus", '-m', "$MemoryMB",
    '-kernel', $ifs,
    '-netdev', "user,id=net0,hostfwd=tcp:127.0.0.1:$Port-10.0.2.15:7878",
    '-device', 'virtio-net-pci,netdev=net0',
    '-display', 'none', '-no-reboot'
)
if (-not $HostClock) { $qargs += @('-accel', 'tcg', '-icount', 'shift=1,sleep=off') }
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
