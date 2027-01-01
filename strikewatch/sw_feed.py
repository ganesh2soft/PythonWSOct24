"""strikewatch: token, contract list and the Upstox live feed (read only)."""
import base64
import gzip
import json
import queue
import threading
import time
import urllib.parse
import uuid
from datetime import date, datetime

from sw_engine import IST
from sw_health import http_get, tls_context

FEED_URL = "wss://api.upstox.com/v3/feed/market-data-feed"
CONTRACT_URL = "https://api.upstox.com/v2/option/contract?instrument_key="
INSTRUMENT_FILE = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
BACKOFF = (1, 2, 4, 8, 15)


# ---------- token ----------
def read_token(path):
    """Returns (token, expiry datetime or None). The token is never printed or logged."""
    token = None
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            name, eq, value = line.partition("=")
            if eq and name.strip() == "UPSTOX_ANALYTICS_TOKEN":
                token = value.strip().strip("\"'")
    if not token:
        return None, None
    try:
        part = token.split(".")[1]
        payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return token, datetime.fromtimestamp(int(payload["exp"]), IST)
    except Exception:
        return token, None


# ---------- contracts ----------
def load_contracts(token, index_key):
    """Returns ([(expiry, strike, 'CE'|'PE', key)], response headers, source text)."""
    try:
        body, headers = http_get(CONTRACT_URL + urllib.parse.quote(index_key),
                                 {"Authorization": f"Bearer {token}"})
        rows = [(date.fromisoformat(c["expiry"][:10]), int(c["strike_price"]),
                 c["instrument_type"], c["instrument_key"])
                for c in json.loads(body)["data"] if c["instrument_type"] in ("CE", "PE")]
        if rows:
            return rows, headers, "option contract list"
        raise ValueError("Upstox returned an empty contract list")
    except Exception as first:
        if getattr(first, "code", None) == 401:
            raise                               # a bad token must not be hidden by the fallback
        body, headers = http_get(INSTRUMENT_FILE, timeout=60)
        rows = [(datetime.fromtimestamp(c["expiry"] / 1000, IST).date(), int(c["strike_price"]),
                 c["instrument_type"], c["instrument_key"])
                for c in json.loads(gzip.decompress(body))
                if c.get("underlying_key") == index_key and c.get("instrument_type") in ("CE", "PE")]
        return rows, headers, "daily instrument file (contract list failed)"


# ---------- decoding ----------
def decode(raw):
    """Protobuf bytes -> [(key, values)]."""
    from upstox_client.feeder.proto import MarketDataFeedV3_pb2 as pb
    out = []
    for key, feed in pb.FeedResponse.FromString(raw).feeds.items():
        full = feed.fullFeed
        if full.HasField("indexFF"):
            t = full.indexFF.ltpc
            out.append((key, {"ltp": t.ltp, "ltt": int(t.ltt or 0)}))
        elif full.HasField("marketFF"):
            m = full.marketFF
            out.append((key, {"ltp": m.ltpc.ltp, "ltt": int(m.ltpc.ltt or 0), "vwap": m.atp,
                              "oi": m.oi, "volume": int(m.vtt or 0)}))
        elif feed.HasField("ltpc"):
            out.append((key, {"ltp": feed.ltpc.ltp, "ltt": int(feed.ltpc.ltt or 0)}))
    return out


# ---------- live feed ----------
class LiveFeed:
    """Receives only: raw messages go into the queue, so a slow disk or screen cannot stall it.
    Own connection instead of the SDK streamer, because that one switches certificate checks off."""

    def __init__(self, token, index_key, log):
        self._token, self.log = token, log
        self.queue = queue.Queue()
        self.keys = [index_key]
        self.connected = False
        self.fatal = None
        self.note = ""
        self.reconnects = 0
        self._ws = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._fails = 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._ws:
            self._ws.close()

    def subscribe(self, keys):
        with self._lock:
            self.keys += [k for k in keys if k not in self.keys]
            if self.connected:
                self._send(keys)

    def _send(self, keys):
        import websocket
        msg = {"guid": str(uuid.uuid4()), "method": "sub",
               "data": {"mode": "full", "instrumentKeys": list(keys)}}
        try:
            self._ws.send(json.dumps(msg).encode(), opcode=websocket.ABNF.OPCODE_BINARY)
        except Exception as e:
            self.log("ERROR", "subscribe_failed", reason=type(e).__name__)
            self._ws.close()                    # reconnecting subscribes to everything again

    def _opened(self, ws):
        with self._lock:
            self.connected, self.note = True, ""
            self.log("INFO", "connect", instruments=len(self.keys))
            self._send(self.keys)

    def _message(self, ws, raw):
        self._fails = 0
        if isinstance(raw, bytes):
            self.queue.put((time.monotonic(), raw))

    def _error(self, ws, err):
        code = getattr(err, "status_code", None)
        self.note = f"HTTP {code}" if code else type(err).__name__
        if code == 401:
            self.fatal = "Token rejected by Upstox (401). Create a new Analytics Token."
            self._stop.set()

    def _run(self):
        import websocket
        while not self._stop.is_set():
            self._ws = websocket.WebSocketApp(
                FEED_URL, header={"Authorization": f"Bearer {self._token}", "Accept": "*/*"},
                on_open=self._opened, on_message=self._message, on_error=self._error)
            try:
                self._ws.run_forever(ping_interval=10, ping_timeout=8,
                                     sslopt={"context": tls_context()})
            except Exception as e:
                self.note = type(e).__name__
            with self._lock:
                self.connected = False
            if self._stop.is_set():
                break
            wait = BACKOFF[min(self._fails, len(BACKOFF) - 1)]
            self._fails += 1
            self.reconnects += 1
            self.log("WARN", "disconnect", reason=self.note or "closed", retry_seconds=wait)
            self._stop.wait(wait)
