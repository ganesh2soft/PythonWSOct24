"""strikewatch: made-up prices for test mode. Sends the same binary messages as Upstox."""
import math
import queue
import random
import threading
import time
from datetime import datetime, timedelta

from sw_engine import IST


def sim_contracts():
    expiry = (datetime.now(IST) + timedelta(days=4)).date()
    return expiry, {(s, k): f"TEST|{s}{k}" for s in range(23000, 27050, 50) for k in ("CE", "PE")}


def spot_at(t):
    """0-60 s choppy 25,165-25,185 (ATM must hold), then up through 25,190 (ATM must move)."""
    base = 25175 - 10 * math.cos(t / 3)
    return base if t < 60 else base + min(60, (t - 60) * 2)


class SimFeed:
    """Script: 75-90 s silent feed (DOWN), 110-118 s connection lost, then repeats every 150 s."""

    def __init__(self, index_key):
        self.queue, self.keys, self.index_key = queue.Queue(), [index_key], index_key
        self.connected, self.fatal, self.note, self.reconnects = True, None, "", 0
        self._stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def stop(self):
        self._stop.set()

    def subscribe(self, keys):
        self.keys = self.keys + list(keys)

    @staticmethod
    def message(index_key, keys, spot, t):
        from upstox_client.feeder.proto import MarketDataFeedV3_pb2 as pb
        r, ms = pb.FeedResponse(), int(time.time() * 1000)
        for key in keys:
            full = r.feeds[key].fullFeed
            if key == index_key:
                full.indexFF.ltpc.ltp, full.indexFF.ltpc.ltt = round(spot, 2), ms
                continue
            strike, kind = int(key[5:-2]), key[-2:]
            gap = (spot - strike) * (1 if kind == "CE" else -1)
            value = gap / 2 + math.sqrt((gap / 2) ** 2 + 120 ** 2)
            m = full.marketFF
            m.ltpc.ltp, m.ltpc.ltt = round(value * 20) / 20, ms
            m.atp, m.oi, m.vtt = round(value * 0.97, 2), 5_000_000 + 1500 * t, int(1_000_000 + 900 * t)
        return r.SerializeToString()

    def _run(self):
        start = time.monotonic()
        while not self._stop.is_set():
            t = time.monotonic() - start
            phase = t % 150
            up = not 110 <= phase < 118
            if self.connected and not up:
                self.reconnects += 1
            self.connected = up
            if up and not 75 <= phase < 90:
                spot = spot_at(phase) + random.uniform(-1, 1)
                self.queue.put((time.monotonic(), self.message(self.index_key, self.keys, spot, t)))
            self._stop.wait(0.2)
