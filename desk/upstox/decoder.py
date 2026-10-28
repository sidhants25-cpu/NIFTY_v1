"""Decode Upstox v3 protobuf frames into flat tick dicts.

The generated module comes from scripts/fetch_proto.sh. Decoding goes
protobuf -> dict (camelCase, matching Upstox's documented JSON) -> flat
ticks, so `normalise` can be unit-tested without the compiled proto.
"""
from __future__ import annotations

from typing import Any, Iterator

from google.protobuf.json_format import MessageToDict


def _feed_response_cls():
    try:
        from desk.upstox.proto import MarketDataFeed_pb2 as pb
    except ImportError as exc:  # pragma: no cover
        raise ImportError("Run scripts/fetch_proto.sh to compile the Upstox proto first") from exc
    return pb.FeedResponse


def decode_frame(raw: bytes) -> dict[str, Any]:
    msg = _feed_response_cls()()
    msg.ParseFromString(raw)
    return MessageToDict(msg)


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _pct(v: Any) -> float | None:
    # The feed sends IV as a fraction; the option chain and the desk use percent.
    return None if v is None else float(v) * 100


def normalise(frame: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Yield one flat tick per instrument in a decoded live_feed frame."""
    frame_ts = int(frame.get("currentTs", 0))
    for key, feed in (frame.get("feeds") or {}).items():
        tick: dict[str, Any] = {"instrument_key": key, "recv_ts": frame_ts}

        ltpc = feed.get("ltpc")
        greeks = None
        depth: list[dict] = []

        if "fullFeed" in feed:
            ff = feed["fullFeed"]
            body = ff.get("marketFF") or ff.get("indexFF") or {}
            ltpc = body.get("ltpc")
            depth = (body.get("marketLevel") or {}).get("bidAskQuote") or []
            greeks = body.get("optionGreeks")
            tick.update(
                atp=_num(body.get("atp")),
                volume=_num(body.get("vtt")),
                oi=_num(body.get("oi")),
                iv=_pct(body.get("iv")),
                total_buy_qty=_num(body.get("tbq")),
                total_sell_qty=_num(body.get("tsq")),
            )
            ohlc = body.get("marketOHLC", {}).get("ohlc") or []
            day = next((c for c in ohlc if c.get("interval") == "1d"), None)
            if day:
                tick.update(day_open=_num(day.get("open")), day_high=_num(day.get("high")),
                            day_low=_num(day.get("low")))
        elif "firstLevelWithGreeks" in feed:
            fl = feed["firstLevelWithGreeks"]
            ltpc = fl.get("ltpc")
            fd = fl.get("firstDepth")
            depth = [fd] if fd else []
            greeks = fl.get("optionGreeks")
            tick.update(volume=_num(fl.get("vtt")), oi=_num(fl.get("oi")), iv=_pct(fl.get("iv")))

        if ltpc:
            tick.update(
                ltp=_num(ltpc.get("ltp")),
                ltt=int(ltpc["ltt"]) if ltpc.get("ltt") else None,
                ltq=_num(ltpc.get("ltq")),
                prev_close=_num(ltpc.get("cp")),
            )
        if depth:
            top = depth[0]
            tick.update(bid=_num(top.get("bidP")), bid_qty=_num(top.get("bidQ")),
                        ask=_num(top.get("askP")), ask_qty=_num(top.get("askQ")))
        if greeks:
            tick.update({f"greek_{g}": _num(greeks.get(g)) for g in ("delta", "gamma", "theta", "vega", "rho")})
        yield tick
