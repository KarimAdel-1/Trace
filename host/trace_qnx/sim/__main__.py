"""``python -m trace_qnx.sim`` - run the simulated trace-agent until Ctrl+C."""

from __future__ import annotations

import argparse
import logging
import sys

from .server import SimulatorServer, sim_speed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m trace_qnx.sim",
                                     description="Simulated trace-agent (agent protocol trace/1).")
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1)")
    parser.add_argument("--port", type=int, default=7878, help="TCP port (default 7878, 0 = any)")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    server = SimulatorServer(args.host, args.port)
    try:
        port = server.start()
    except OSError as exc:
        print(f"trace sim: cannot listen on {args.host}:{args.port}: {exc}", file=sys.stderr)
        return 1
    speed = sim_speed()
    print(f"trace sim: SIMULATED target listening on {args.host}:{port}"
          + (f" (TRACE_SIM_SPEED={speed:g}x)" if speed > 1 else "") + " - Ctrl+C to stop")
    server.serve_forever()
    print("trace sim: stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
