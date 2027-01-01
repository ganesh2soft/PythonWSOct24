"""strikewatch: feed status while running, and the PASS/FAIL check at start."""
import json
import ssl
import time
import urllib.error
import urllib.request
from collections import deque
from datetime import datetime
from email.utils import parsedate_to_datetime
from functools import lru_cache

from sw_engine import IST, hhmm, minute_of, pick_expiry


class Health:
    """OK / SLOW / DOWN / UNSTABLE, plus CLOSED and NO TICKS. Nifty and the options are timed
    separately and the worse one counts: fast Nifty ticks must not hide a dead option feed."""

    def __init__(self, cfg, expiry, always_open=False):
        self.cfg, self.expiry, self.always_open = cfg, expiry, always_open
        self.started = None
        self.drops = deque()
        self.unstable = False
        self.down_since = None     # (monotonic, wall clock) of the last good tick
        self.drops_today = 0

    def session(self, wall):
        """(index trading, options trading) by the clock."""
        if self.always_open:
            return True, True
        if wall.weekday() >= 5:
            return False, False
        m, c = minute_of(wall), self.cfg
        if m < hhmm(c["market_open"]):
            return False, False
        close = c["expiring_options_close"] if wall.date() == self.expiry else c["options_close"]
        return m < hhmm(c["index_close"]), m < hhmm(close) and wall.date() <= self.expiry

    def evaluate(self, engine, connected, now, wall):
        """Returns (status, age, events). events: list of (name, fields) to log."""
        events = []
        if self.started is None:
            self.started = now
        index_on, options_on = self.session(wall)
        if not (index_on or options_on):
            self.down_since = None
            return "CLOSED", None, events

        ages = []
        if index_on:
            ages.append(engine.index_age(now))
        if options_on:
            ages.append(engine.option_age(now))
        waiting = any(a is None for a in ages)
        age = now - self.started if waiting else max(ages)

        traded = engine.index.traded_on()
        if (connected and not self.always_open and index_on and traded
                and traded.date() < wall.date() and minute_of(wall) > hhmm(self.cfg["market_open"])):
            return "NO TICKS", None, events     # holiday, or nothing has traded today

        limit = self.cfg["down_after_seconds"]
        down = age > limit or (not connected and not (waiting and age <= limit))
        if down and self.down_since is None:
            self.down_since = (now - age, wall.timestamp() - age)
            self.drops.append(now)
            self.drops_today += 1
            events.append(("down", {"last_tick_age": round(age, 1), "connected": connected}))
        elif not down and self.down_since is not None:
            t0, w0 = self.down_since
            self.down_since = None
            engine.reset_history()
            self.drops[-1] = now    # the clean period starts when the feed is back
            events.append(("gap", {
                "start": datetime.fromtimestamp(w0, IST).isoformat(timespec="seconds"),
                "end": wall.isoformat(timespec="seconds"), "seconds": round(now - t0, 1)}))

        while self.drops and now - self.drops[0] > self.cfg["unstable_window_seconds"]:
            self.drops.popleft()
        if len(self.drops) >= self.cfg["unstable_drops"]:
            self.unstable = True
        if self.unstable and not down and (
                not self.drops or now - self.drops[-1] >= self.cfg["unstable_clean_seconds"]):
            self.unstable = False
            self.drops.clear()

        if down:
            return "DOWN", age, events
        if waiting:
            return "STARTING", age, events
        if self.unstable:
            return "UNSTABLE", age, events
        return ("SLOW" if age > self.cfg["slow_after_seconds"] else "OK"), age, events


# ---------- start-up check ----------
@lru_cache(maxsize=1)
def tls_context():
    """Certificate checking stays on. Windows' own store plus the certifi list.
    Loaded once: it is slow on Windows and would delay every reconnect."""
    ctx = ssl.create_default_context()
    try:
        import certifi
        ctx.load_verify_locations(certifi.where())
    except ImportError:
        pass
    return ctx


def http_get(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
                                               "User-Agent": "strikewatch/1", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout,
                                context=tls_context() if url.startswith("https") else None) as r:
        return r.read(), r.headers


def explain(err):
    """Short reason without URLs or headers, so the token can never leak into a log."""
    if isinstance(err, urllib.error.HTTPError):
        return {401: "token rejected (401): expired or revoked",
                403: "refused (403)", 429: "too many requests (429)"}.get(err.code, f"HTTP {err.code}")
    if isinstance(err, urllib.error.URLError):
        return f"no connection ({type(err.reason).__name__})"
    if isinstance(err, ValueError) and not isinstance(err, json.JSONDecodeError):
        return str(err)
    return type(err).__name__


def startup_check(cfg, token_info, load_contracts, log_dir, show=print):
    """Prints PASS/FAIL. Returns (ok, expiry, contracts)."""
    result = {"ok": True}

    def line(state, name, note=""):
        if state == "FAIL":
            result["ok"] = False
        show(f"  {state:<5} {name:<16} {note}")

    show("strikewatch check")
    token, exp = token_info
    now = datetime.now(IST)
    if not token:
        line("FAIL", "Token", "UPSTOX_ANALYTICS_TOKEN not found in sw-.env")
        return False, None, None
    if exp is None:
        line("WARN", "Token", "found, but its expiry date could not be read")
    else:
        days = (exp - now).days
        when = exp.strftime("%d %b %Y")
        if exp <= now:
            line("FAIL", "Token", f"expired on {when}")
        elif days <= cfg["token_warn_days"]:
            line("WARN", "Token", f"expires in {days} days ({when}): create a new one soon")
        else:
            line("PASS", "Token", f"valid until {when}")

    expiry = contracts = None
    try:
        all_contracts, headers, source = load_contracts()
        line("PASS", "Upstox", source)
        try:
            expiry = pick_expiry([c[0] for c in all_contracts], now, cfg)
            contracts = {(c[1], c[2]): c[3] for c in all_contracts if c[0] == expiry}
            line("PASS", "Expiry", f"{expiry:%a %d %b %Y}, {len(contracts)} contracts")
        except ValueError as e:
            line("FAIL", "Expiry", str(e))
        try:
            skew = abs((datetime.now(IST) - parsedate_to_datetime(headers["Date"])).total_seconds())
            line("PASS" if skew <= 3 else "WARN" if skew <= 10 else "FAIL", "PC clock",
                 f"{skew:.0f} s from Upstox" + ("" if skew <= 3 else ": sync the Windows clock"))
        except (TypeError, ValueError):
            line("WARN", "PC clock", "could not be compared")
    except Exception as e:                      # reported by reason only
        line("FAIL", "Upstox", explain(e))

    try:
        log_dir.mkdir(exist_ok=True)
        probe = log_dir / "sw-write-test.tmp"
        probe.write_text("ok")
        probe.unlink()
        line("PASS", "Logs folder", str(log_dir))
    except OSError as e:
        line("FAIL", "Logs folder", type(e).__name__)

    for name, key in (("Loki", "loki_ready_url"), ("sw-alloy", "alloy_ready_url")):
        try:
            http_get(cfg[key], timeout=2)
            line("PASS", name)
        except Exception:
            line("WARN", name, "not reachable: Grafana will not update, strikewatch still runs")
    return result["ok"], expiry, contracts
