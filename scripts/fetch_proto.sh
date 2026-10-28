#!/usr/bin/env bash
# Downloads Upstox's v3 market-data protobuf schema and compiles it to Python.
# Run once after install (and again if Upstox revises the schema).
set -euo pipefail
cd "$(dirname "$0")/../desk/upstox/proto"
curl -fsSL -o MarketDataFeed.proto \
  https://assets.upstox.com/feed/market-data-feed/v3/MarketDataFeed.proto
python -m grpc_tools.protoc -I. --python_out=. MarketDataFeed.proto
echo "Compiled $(pwd)/MarketDataFeed_pb2.py"
