"""Entry point to launch MediSync AI Medicine Supply Intelligence Platform."""

import argparse
from app.config import DEFAULT_HOST, DEFAULT_PORT
from app.server import run_server


def main() -> None:
    parser = argparse.ArgumentParser(description="Run MediSync AI Medicine Supply Intelligence Platform")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Bind port (default: 8090)")
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)


if __name__ == "__main__":
    main()
