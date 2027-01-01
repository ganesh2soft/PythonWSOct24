"""strikewatch: CSV and app log. Runs in its own thread; a locked file never stops the screen."""
import json
import queue
import threading
import time
from datetime import datetime

from sw_engine import IST

COLUMNS = "time,expiry,nifty,atm,strike,type,ltp,vwap,oi,volume,last_trade_time"


def num(x):
    if x is None:
        return ""
    x = round(x, 2)
    return str(int(x)) if x == int(x) else str(x)


class Logger:
    def __init__(self, folder, test=False):
        self.folder, self.prefix = folder, "sw-TEST-" if test else "sw-"
        folder.mkdir(exist_ok=True)
        self.queue = queue.Queue()
        self.pending = {}                       # file -> lines waiting to be written
        self.locked = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    # ----- called by the program -----
    def log(self, level, event, **fields):
        t = datetime.now(IST).isoformat(timespec="seconds")
        extra = "".join(f" {k}={json.dumps(v) if isinstance(v, str) else str(v).lower() if isinstance(v, bool) else v}"
                        for k, v in fields.items())
        self.queue.put((self.folder / f"{self.prefix}app.log", None,
                        [f"{t} level={level} event={event}{extra}"]))

    def snapshot(self, engine, wall):
        t, rows = wall.isoformat(timespec="seconds"), []
        for o in sorted(engine.options.values(), key=lambda o: (o.strike, o.kind)):
            if o.ltp is None:
                continue
            traded = o.traded_on()
            rows.append(",".join((t, engine.expiry.isoformat(), num(engine.index.ltp), str(engine.atm),
                                  str(o.strike), o.kind, num(o.ltp), num(o.vwap), num(o.oi),
                                  num(o.volume), traded.isoformat(timespec="seconds") if traded else "")))
        if rows:
            self.queue.put((self.folder / f"{self.prefix}{wall:%Y-%m-%d}_data.csv", COLUMNS, rows))

    def waiting_rows(self):
        return sum(len(lines) for _, lines in self.pending.values())

    def close(self):
        self._stop.set()
        self._thread.join(timeout=5)

    # ----- writer thread -----
    def _collect(self, wait):
        try:
            item = self.queue.get(timeout=wait)
            while True:
                path, header, lines = item
                self.pending.setdefault(path, (header, []))[1].extend(lines)
                item = self.queue.get_nowait()
        except queue.Empty:
            pass

    def _write(self, path, header, lines):
        new = header and (not path.exists() or path.stat().st_size == 0)
        text = "\n".join(([header] if new else []) + lines) + "\n"
        with open(path, "a", encoding="utf-8", newline="\n") as f:
            f.write(text)

    def _flush(self):
        locked = ""
        for path in list(self.pending):
            header, lines = self.pending[path]
            try:
                self._write(path, header, lines)
                del self.pending[path]
            except OSError:                     # open in Excel, disk full: keep and retry
                locked = path.name
        self.locked = locked

    def _run(self):
        while not self._stop.is_set():
            self._collect(1.0)
            if self.pending:
                self._flush()
                if self.locked:
                    time.sleep(1)
        self._collect(0.05)
        self._flush()
        for path, (header, lines) in self.pending.items():     # still locked at exit
            spare = path.with_name(f"{path.stem}_unsaved-{datetime.now(IST):%H%M%S}{path.suffix}")
            try:
                self._write(spare, header, lines)
            except OSError:
                pass
