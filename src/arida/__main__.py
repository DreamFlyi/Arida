from __future__ import annotations

import argparse
import asyncio
import json
import logging
import multiprocessing
import sys


def main():
    multiprocessing.freeze_support()
    parser = argparse.ArgumentParser(description="Arida ADB + Frida MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"])
    parser.add_argument("--cli", action="store_true", help="Open the interactive Android console")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--doctor", action="store_true", help="Print local diagnostics and exit")
    parser.add_argument("--worker", help=argparse.SUPPRESS)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    if args.worker:
        from .worker import main as worker_main

        worker_main(args.worker)
        return
    if args.doctor:
        from .service import Service

        async def diagnose():
            service = Service()
            try:
                print(json.dumps(await service.doctor(), indent=2))
            finally:
                await service.close()

        asyncio.run(diagnose())
        return
    if args.cli or (args.transport is None and sys.stdin.isatty() and sys.stdout.isatty()):
        from .cli import Console
        from .service import Service

        async def console():
            service = Service()
            await Console(service).run()

        asyncio.run(console())
        return
    from .server import create_server

    create_server(port=args.port).run(transport=args.transport or "stdio")


if __name__ == "__main__":
    main()
