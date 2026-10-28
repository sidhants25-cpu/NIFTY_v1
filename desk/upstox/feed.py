"""Upstox v3 market-data websocket: subscribe, decode, reconnect, re-centre strikes."""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections import defaultdict
from typing import Callable

import httpx
import websockets

from desk.upstox.client import UpstoxClient, UpstoxError
from desk.upstox.decoder import decode_frame, normalise
from desk.upstox.instruments import Universe

log = logging.getLogger(__name__)

TickHandler = Callable[[dict], None]

# Per-mode key limits from the v3 feed docs (normal plan): first number when only
# that mode is used, second when several modes share one connection.
MODE_LIMITS = {"ltpc": (5000, 2000), "option_greeks": (3000, 2000), "full": (2000, 1500), "full_d30": (50, 50)}


class Subscriptions:
    """Desired subscription set, grouped by mode."""

    def __init__(self) -> None:
        self.by_mode: defaultdict[str, set[str]] = defaultdict(set)

    def set(self, mode: str, keys: set[str]) -> None:
        self.by_mode[mode] = set(keys)

    def all_keys(self) -> set[str]:
        return set().union(*self.by_mode.values()) if self.by_mode else set()

    def check_limits(self) -> None:
        used = {m: len(k) for m, k in self.by_mode.items() if k}
        for mode, n in used.items():
            alone, combined = MODE_LIMITS[mode]
            cap = alone if len(used) == 1 else combined
            if n > cap:
                raise ValueError(f"{n} keys in mode {mode!r} exceeds Upstox's limit of {cap}")


def build_subscriptions(universe: Universe, spot: float, cfg: dict,
                        pinned: set[str] = frozenset()) -> Subscriptions:
    """pinned: option keys that stay subscribed wherever spot is (legs of open positions)."""
    fcfg, ucfg = cfg["feed"], cfg["universe"]
    subs = Subscriptions()
    subs.set(fcfg["index_mode"], {universe.index_key, universe.vix_key})
    subs.by_mode[fcfg["futures_mode"]] |= set(universe.futures["instrument_key"])
    subs.by_mode[fcfg["equity_mode"]] |= set(universe.constituents["instrument_key"])
    near = universe.strikes_near(spot, ucfg["strikes_each_side"])
    subs.by_mode[fcfg["option_mode"]] |= set(near["instrument_key"]) | set(pinned)
    subs.check_limits()
    return subs


def _msg(method: str, mode: str | None, keys: list[str]) -> bytes:
    data: dict = {"instrumentKeys": keys}
    if mode:
        data["mode"] = mode
    # Upstox requires the request to be sent as a binary frame.
    return json.dumps({"guid": uuid.uuid4().hex, "method": method, "data": data}).encode()


class MarketFeed:
    def __init__(
        self,
        client: UpstoxClient,
        universe: Universe,
        cfg: dict,
        on_tick: TickHandler,
        pinned: Callable[[], set[str]] = set,
    ) -> None:
        self.client = client
        self.pinned = pinned
        self.universe = universe
        self.cfg = cfg
        self.on_tick = on_tick
        self.subs = Subscriptions()
        self._ws = None
        self._centre: float | None = None
        self.connected = asyncio.Event()

    async def run(self, initial_spot: float) -> None:
        self.subs = build_subscriptions(self.universe, initial_spot, self.cfg, self.pinned())
        self._centre = self.universe.atm_strike(initial_spot)
        backoff = 1
        while True:
            try:
                url = await asyncio.to_thread(self.client.feed_authorize_url)  # single-use URL
                async with websockets.connect(url, max_size=None, ping_interval=20, ping_timeout=20) as ws:
                    self._ws = ws
                    await self._subscribe_all()
                    self.connected.set()
                    backoff = 1
                    async for raw in ws:
                        if isinstance(raw, bytes):
                            self._handle(raw)
            except (websockets.WebSocketException, httpx.TransportError, OSError) as exc:
                log.warning("feed disconnected: %s", exc)
            except UpstoxError as exc:
                if exc.auth:  # an expired or refused token: retrying cannot fix it
                    raise
                log.warning("feed authorise failed, retrying: %s", exc)
            finally:
                self._ws = None
                self.connected.clear()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, self.cfg["feed"]["max_reconnect_backoff_s"])

    def _handle(self, raw: bytes) -> None:
        try:
            frame = decode_frame(raw)
        except Exception:  # a bad frame must not kill the feed
            log.exception("could not decode frame")
            return
        if frame.get("type") == "market_info":
            log.info("market status: %s", frame.get("marketInfo"))
            return
        for tick in normalise(frame):
            self.on_tick(tick)
            if tick["instrument_key"] == self.universe.index_key and tick.get("ltp"):
                self._maybe_recentre(tick["ltp"])

    async def _subscribe_all(self) -> None:
        for mode, keys in self.subs.by_mode.items():
            if keys:
                await self._ws.send(_msg("sub", mode, sorted(keys)))

    def _maybe_recentre(self, spot: float) -> None:
        atm = self.universe.atm_strike(spot)
        threshold = self.cfg["universe"]["recentre_after_strikes"] * self.universe.strike_step
        if self._centre is not None and abs(atm - self._centre) < threshold:
            return
        old_mode = self.cfg["feed"]["option_mode"]
        new = build_subscriptions(self.universe, spot, self.cfg, self.pinned())
        added = new.all_keys() - self.subs.all_keys()
        removed = self.subs.all_keys() - new.all_keys()
        self.subs, self._centre = new, atm
        log.info("re-centring option strikes on %s (+%d / -%d)", atm, len(added), len(removed))
        if self._ws is not None:
            asyncio.get_running_loop().create_task(self._resubscribe(old_mode, added, removed))

    async def _resubscribe(self, mode: str, added: set[str], removed: set[str]) -> None:
        if removed:
            await self._ws.send(_msg("unsub", None, sorted(removed)))
        if added:
            await self._ws.send(_msg("sub", mode, sorted(added)))
