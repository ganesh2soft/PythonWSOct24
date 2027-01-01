"""strikewatch: live Nifty option strikes. Reads and displays only; it cannot place orders.
Usage: sw-main.py [live | check | test]"""
import json
import queue
import sys
import time
from datetime import datetime
from pathlib import Path

from sw_engine import IST, Engine, InferRow
from sw_feed import LiveFeed, decode, load_contracts, read_token
from sw_health import Health, startup_check
from sw_logger import Logger
from sw_screen import Screen, build, setup_console

HERE = Path(__file__).resolve().parent


def drain(feed, engine, log):
    """Apply every waiting message. Returns (messages, age of the oldest one)."""
    count, lag = 0, 0.0
    while count < 5000:
        try:
            received, raw = feed.queue.get_nowait()
        except queue.Empty:
            break
        count += 1
        lag = max(lag, time.monotonic() - received)
        try:
            ticks = decode(raw)
        except Exception as e:
            log("ERROR", "decode_failed", reason=type(e).__name__)
            continue
        for key, values in ticks:
            old = engine.atm
            if engine.on_tick(key, received, **values) and old is not None:
                log("INFO", "atm_change", old=old, new=engine.atm, nifty=round(engine.index.ltp, 2))
            new = engine.keys_to_subscribe()
            if new:
                feed.subscribe(new)
                log("INFO", "subscribe", added=len(new), centre=engine.centre)
    return count, lag


def run(cfg, feed, engine, health, logger, test=False, seconds=None, screen=None):
    log = logger.log
    log("INFO", "start", expiry=engine.expiry.isoformat(), mode="test" if test else "live")
    feed.start()
    begin = time.monotonic()
    next_csv = next_beat = begin
    ticks, last_status, infer_row = 0, None, InferRow()
    try:
        while seconds is None or time.monotonic() - begin < seconds:
            loop = time.monotonic()
            count, lag = drain(feed, engine, log)
            ticks += count
            now, wall = time.monotonic(), datetime.now(IST)
            status, age, events = health.evaluate(engine, feed.connected, now, wall)
            for name, fields in events:
                log("WARN", name, **fields)
            if status != last_status:
                log("INFO", "status", status=status.replace(" ", "_"))
                last_status = status

            rule = engine.inference(now) if status in ("OK", "SLOW", "UNSTABLE") else None
            text, active, event = infer_row.update(rule, wall)
            if event:
                log("INFO", "inference", change=event, rule="seller_market",
                    nifty=engine.index.ltp, atm=engine.atm)

            if now >= next_csv:
                next_csv = now + cfg["csv_every_seconds"]
                if status in ("OK", "SLOW", "UNSTABLE"):        # never record stale prices
                    logger.snapshot(engine, wall)
            if now >= next_beat:
                if next_beat != begin:
                    log("INFO", "heartbeat", status=status.replace(" ", "_"), messages_per_min=ticks,
                        reconnects=feed.reconnects, drops=health.drops_today)
                ticks, next_beat = 0, now + cfg["heartbeat_seconds"]

            notes = []
            if feed.fatal:
                notes.append(feed.fatal)
            elif not feed.connected and feed.note:
                notes.append(f"Reconnecting... ({feed.note})")
            if lag > 2:
                notes.append(f"Screen is {lag:.0f}s behind the feed")
            if logger.locked:
                notes.append(f"{logger.locked} is open elsewhere (Excel?): {logger.waiting_rows()} rows waiting")
            if status == "NO TICKS":
                notes.append("Nothing has traded today: market holiday, or the feed is not updating.")
            if screen:
                screen.draw(build(engine, status, age, wall, now, test, notes, (text, active)))
            time.sleep(max(0.02, cfg["screen_refresh_seconds"] - (time.monotonic() - loop)))
    except KeyboardInterrupt:
        pass
    finally:
        feed.stop()
        log("INFO", "stop", drops=health.drops_today)
        if screen:
            screen.close()
        logger.close()


def feed_check(cfg, token, expiry, contracts):
    """Connects once and waits for a Nifty price and an ATM option price."""
    feed = LiveFeed(token, cfg["index_key"], lambda *a, **k: None)
    engine = Engine(cfg, expiry, contracts)
    feed.start()
    end = time.monotonic() + 20
    ok = False
    while time.monotonic() < end and not feed.fatal and not ok:
        drain(feed, engine, lambda *a, **k: None)
        ce = engine.option(engine.atm, "CE") if engine.atm else None
        ok = bool(ce and ce.ltp)
        time.sleep(0.1)
    feed.stop()
    if ok:
        print(f"  PASS  Live feed        Nifty {engine.index.ltp}, {engine.atm} CE {ce.ltp}")
    else:
        print(f"  FAIL  Live feed        {feed.fatal or feed.note or 'no prices within 20 seconds'}")
    return ok


def main():
    mode = (sys.argv[1] if len(sys.argv) > 1 else "live").lower()
    if mode not in ("live", "check", "test"):
        print(__doc__)
        return 2
    setup_console()
    cfg = json.loads((HERE / "sw-config.json").read_text(encoding="utf-8"))
    logs = HERE / "logs"

    if mode == "test":
        from sw_sim import SimFeed, sim_contracts
        expiry, contracts = sim_contracts()
        run(cfg, SimFeed(cfg["index_key"]), Engine(cfg, expiry, contracts),
            Health(cfg, expiry, always_open=True), Logger(logs, test=True), test=True, screen=Screen())
        return 0

    token, exp = read_token(HERE / "sw-.env")
    ok, expiry, contracts = startup_check(
        cfg, (token, exp), lambda: load_contracts(token, cfg["index_key"]), logs)
    if mode == "check":
        ok = ok and feed_check(cfg, token, expiry, contracts)
        print("\nAll good." if ok else "\nNot ready: fix the FAIL lines above.")
        return 0 if ok else 1
    if not ok:
        print("\nNot started: fix the FAIL lines above.")
        return 1
    time.sleep(2)
    logger = Logger(logs)
    run(cfg, LiveFeed(token, cfg["index_key"], logger.log), Engine(cfg, expiry, contracts),
        Health(cfg, expiry), logger, screen=Screen())
    return 0


if __name__ == "__main__":
    sys.exit(main())
