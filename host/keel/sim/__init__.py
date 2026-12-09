"""Keel target simulator.

A stand-in for ``keel-agent`` that speaks the exact agent control protocol (PROTOCOL.md section 4)
over TCP and generates evidence from a deterministic behavioural model of the brake-by-wire demo.
Every event it emits carries ``"simulated": true``.

    >>> from keel.sim import SimulatorServer
    >>> sim = SimulatorServer()          # 127.0.0.1, ephemeral port
    >>> port = sim.start()
    >>> sim.stop()

Run standalone with ``python -m keel.sim --port 7878``.
"""

from .server import TARGET_INFO, SimulatorServer, sim_speed

__all__ = ["SimulatorServer", "TARGET_INFO", "sim_speed"]
