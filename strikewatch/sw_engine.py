"""strikewatch: latest values, ATM with buffer, 1-minute change. No network, no files."""
import math
from collections import deque
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
OI_WINDOW = 180        # seconds: the OI column compares with 3 minutes ago
ENDED_NOTE = 180       # seconds the "ended" note stays in the Infer row
SELLER_MARKET = "SELLER MARKET - NO FRESH BUY"
OI_TOLERANCE = 30      # no OI reading that close to 3 minutes ago: show a dash


def round_half_up(x):
    """142.5 -> 143, 142.45 -> 142, -5.5 -> -6 (halves go away from zero)."""
    x = round(x, 4)
    return int(math.copysign(math.floor(abs(x) + 0.5), x))


def hhmm(text):
    h, m = text.split(":")
    return int(h) * 60 + int(m)


def minute_of(dt):
    return dt.hour * 60 + dt.minute


def pick_expiry(expiries, now, cfg):
    """Earliest expiry today or later. On expiry day, after the close, the next one."""
    today = now.date()
    closed = minute_of(now) >= hhmm(cfg["expiring_options_close"])
    valid = sorted(e for e in set(expiries) if e > today or (e == today and not closed))
    if not valid:
        raise ValueError("no current expiry found in the Upstox contract list")
    days = (valid[0] - today).days
    if days > cfg["max_days_to_expiry"]:
        raise ValueError(f"nearest expiry {valid[0]} is {days} days away; expected this week's")
    return valid[0]


class Instrument:
    """One subscribed key. Prices stay exact here; rounding happens on the screen only."""

    def __init__(self, strike=None, kind=None):
        self.strike, self.kind = strike, kind
        self.ltp = self.vwap = self.oi = self.volume = None
        self.ltt = None            # exchange time of the last trade, ms
        self.last_tick = None      # monotonic seconds when we last heard about it
        self.history = deque()     # (monotonic, ltp), one entry kept from before the minute
        self.oi_history = deque()  # (monotonic, oi), at most one entry a second

    def update(self, now, ltp=None, ltt=None, vwap=None, oi=None, volume=None):
        self.last_tick = now
        if ltp:
            self.ltp = ltp
            self.history.append((now, ltp))
        if ltt:
            self.ltt = ltt
        if vwap:
            self.vwap = vwap
        if volume is not None:
            self.volume = volume
        if oi:
            self.oi = oi
            if not self.oi_history or now - self.oi_history[-1][0] >= 1:
                self.oi_history.append((now, oi))

    def change_1m(self, now):
        h = self.history
        while len(h) > 1 and h[1][0] <= now - 60:
            h.popleft()
        if not h or h[0][0] > now - 60 or self.ltp is None:
            return None            # less than a minute of data: stay blank
        return self.ltp - h[0][1]

    def oi_change_3m(self, now):
        """OI now minus the captured OI of 3 minutes ago. None (a dash) when that is not available."""
        h, then = self.oi_history, now - OI_WINDOW
        while len(h) > 1 and h[1][0] <= then:
            h.popleft()
        if not h or not then - OI_TOLERANCE <= h[0][0] <= then:
            return None
        return self.oi - h[0][1]

    def traded_on(self):
        return None if not self.ltt else datetime.fromtimestamp(self.ltt / 1000, IST)


class Engine:
    def __init__(self, cfg, expiry, contracts):
        """contracts: {(strike, 'CE'|'PE'): instrument_key}, all of the one chosen expiry."""
        self.cfg, self.expiry, self.contracts = cfg, expiry, contracts
        self.step = cfg["strike_step"]
        self.index = Instrument()
        self.options = {}          # key -> Instrument
        self.atm = None
        self.centre = None         # strike the subscription is centred on
        self.atm_moves = 0

    # ----- ATM -----
    def _nearest(self, spot):
        return int(math.floor(spot / self.step + 0.5)) * self.step

    def _update_atm(self):
        spot = self.index.ltp
        if spot is None:
            return False
        if self.atm is None:
            self.atm = self._nearest(spot)
            return True
        if abs(spot - self.atm) > self.cfg["atm_buffer_points"]:
            self.atm = self._nearest(spot)
            self.atm_moves += 1
            return True
        return False

    def keys_to_subscribe(self):
        """New option keys needed now. Old ones are kept, so a strike can be followed all day."""
        if self.atm is None:
            return []
        if self.centre is not None and abs(self.atm - self.centre) < 2 * self.step:
            return []
        self.centre = self.atm
        new, n = [], self.cfg["strikes_subscribed_each_side"]
        for i in range(-n, n + 1):
            for kind in ("CE", "PE"):
                strike = self.atm + i * self.step
                key = self.contracts.get((strike, kind))
                if key and key not in self.options:
                    self.options[key] = Instrument(strike, kind)
                    new.append(key)
        return new

    # ----- ticks -----
    def on_tick(self, key, now, **values):
        """Returns True when the ATM moved."""
        if key == self.cfg["index_key"]:
            self.index.update(now, **values)
            return self._update_atm()
        inst = self.options.get(key)
        if inst:
            inst.update(now, **values)
        return False

    def reset_history(self):
        """After a gap: 1-minute changes must not span missing data."""
        for inst in (self.index, *self.options.values()):
            inst.history.clear()

    # ----- views -----
    def option(self, strike, kind):
        return self.options.get(self.contracts.get((strike, kind)))

    def rows(self):
        """[(label, ce_strike, ce, pe_strike, pe)] from deepest ITM to furthest OTM."""
        if self.atm is None:
            return []
        n, out = self.cfg["strikes_shown_each_side"], []
        for i in range(-n, n + 1):
            label = "ATM" if i == 0 else f"{'ITM' if i < 0 else 'OTM'} {abs(i)}"
            ce, pe = self.atm + i * self.step, self.atm - i * self.step
            out.append((label, ce, self.option(ce, "CE"), pe, self.option(pe, "PE")))
        return out

    def inference(self, now):
        """Rule 1 (Deeps, 1 Jan 2027): OI 3m Chg is up in all 5 CEs and all 5 PEs on screen.
        "" when no rule applies, None when any OI 3m Chg is missing."""
        changes = [o.oi_change_3m(now) if o else None for r in self.rows() for o in (r[2], r[4])]
        if not changes or None in changes:
            return None
        return SELLER_MARKET if all(c > 0 for c in changes) else ""

    def index_age(self, now):
        return None if self.index.last_tick is None else now - self.index.last_tick

    def option_age(self, now):
        ticks = [o.last_tick for k in ("CE", "PE")
                 if self.atm is not None and (o := self.option(self.atm, k)) and o.last_tick is not None]
        return now - max(ticks) if ticks else None


class InferRow:
    """Text of the Infer row: start time while the rule applies, then an "ended" note."""

    def __init__(self):
        self.since = self.ended = None      # IST date and time

    def update(self, rule, wall):
        """rule: Engine.inference(), or None when the feed is not usable.
        Returns (text, active, event); event is "start", "end", "lost" or None."""
        was = self.since
        if rule is None:                    # no data: claim nothing, not even that it ended
            self.since = self.ended = None
            return "", False, "lost" if was else None
        if rule:
            self.since, self.ended = was or wall, None
            minutes = int((wall - self.since).total_seconds() // 60)
            length = f", {minutes} min" if minutes else ""
            return f"{rule}   (since {self.since:%H:%M}{length})", True, None if was else "start"
        if was:
            self.since, self.ended = None, wall
        if self.ended and (wall - self.ended).total_seconds() < ENDED_NOTE:
            return f"Seller market ended {self.ended:%H:%M}", False, "end" if was else None
        self.ended = None
        return "", False, None
