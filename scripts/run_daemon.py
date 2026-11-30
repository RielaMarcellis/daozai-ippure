#!/usr/bin/env python3
"""Entry point for the standalone Daozai IPPure monitor daemon (127.0.0.1:18766)."""

from __future__ import annotations

import argparse
import signal
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from daozai_ippure.config import load_config  # noqa: E402
from daozai_ippure.monitor import IPPureMonitor  # noqa: E402
from daozai_ippure.server import create_server  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Daozai IPPure local daemon")
    parser.add_argument("--config", type=str, default=None, help="Path to JSON config file")
    parser.add_argument("--port", type=int, default=None, help="Override listen port")
    args = parser.parse_args()

    config = load_config(config_path=args.config)
    if args.port is not None:
        config.port = args.port

    monitor = IPPureMonitor(config)
    server = create_server(monitor)

    def _shutdown(_signum: int, _frame: object) -> None:
        server.shutdown()

    signal.signal(signal.SIGINT, _shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _shutdown)

    monitor.start()
    print(
        f"[daozai-ippure] listening on http://127.0.0.1:{config.port} "
        f"(snapshot: /api/daozai/snapshot, health: /health)",
        flush=True,
    )
    try:
        server.serve_forever()
    finally:
        monitor.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
