"""Cross-platform version of fetch_proto.sh (works on Windows without bash).

Usage:  python -m scripts.fetch_proto
"""
from __future__ import annotations

from importlib.resources import files
from pathlib import Path

import httpx
from grpc_tools import protoc

URL = "https://assets.upstox.com/feed/market-data-feed/v3/MarketDataFeed.proto"
OUT = Path(__file__).resolve().parent.parent / "desk" / "upstox" / "proto"


def main() -> None:
    resp = httpx.get(URL, timeout=30, follow_redirects=True)
    resp.raise_for_status()
    (OUT / "MarketDataFeed.proto").write_bytes(resp.content)
    if protoc.main(["protoc", f"-I{OUT}", f"-I{files('grpc_tools') / '_proto'}", f"--python_out={OUT}", str(OUT / "MarketDataFeed.proto")]) != 0:
        raise SystemExit("protoc failed")
    print(f"Compiled {OUT / 'MarketDataFeed_pb2.py'}")


if __name__ == "__main__":
    main()
