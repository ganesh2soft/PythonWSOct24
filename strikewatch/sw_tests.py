"""strikewatch: offline tests with made-up data. Run: sw-start.bat test (runs these first)."""
import importlib.util
import io
import json
import re
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import sw_feed
import sw_logger
from sw_engine import IST, Engine, InferRow, Instrument, pick_expiry, round_half_up
from sw_health import Health
from sw_screen import build
from sw_sim import SimFeed

HERE = Path(__file__).resolve().parent
CFG = json.loads((HERE / "sw-config.json").read_text(encoding="utf-8"))
IDX = CFG["index_key"]
EXP = date(2027, 1, 5)
CHAIN = {(s, k): f"TEST|{s}{k}" for s in range(24000, 26050, 50) for k in ("CE", "PE")}


def at(d, h, m, s=0):
    return datetime(2027, 1, d, h, m, s, tzinfo=IST)


def ms(dt):
    return int(dt.timestamp() * 1000)


def engine():
    return Engine(CFG, EXP, CHAIN)


def tick_all(e, t, wall, spot=25150):
    e.on_tick(IDX, t, ltp=spot, ltt=ms(wall))
    e.keys_to_subscribe()
    for k in e.options:
        e.on_tick(k, t, ltp=100.0, ltt=ms(wall), oi=1000.0)


def plain(lines):
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", "\n".join(lines))


class Expiry(unittest.TestCase):
    many = [date(2027, 1, 19), date(2027, 1, 12), EXP, date(2026, 12, 29), date(2027, 1, 28)]

    def test_only_current_week(self):
        self.assertEqual(pick_expiry(self.many, at(1, 10, 0), CFG), EXP)

    def test_expiry_day_before_and_after_close(self):
        self.assertEqual(pick_expiry(self.many, at(5, 15, 29), CFG), EXP)
        self.assertEqual(pick_expiry(self.many, at(5, 15, 30), CFG), date(2027, 1, 12))

    def test_holiday_shift(self):
        self.assertEqual(pick_expiry([date(2027, 1, 4), date(2027, 1, 12)], at(1, 10, 0), CFG), date(2027, 1, 4))

    def test_far_or_missing_expiry_stops(self):
        for bad in ([date(2027, 1, 28)], []):
            with self.assertRaises(ValueError):
                pick_expiry(bad, at(1, 10, 0), CFG)


class Atm(unittest.TestCase):
    def test_choppy_market_holds(self):
        e = engine()
        e.on_tick(IDX, 0, ltp=25150)
        for i in range(200):
            e.on_tick(IDX, i, ltp=25165 if i % 2 else 25185)
        self.assertEqual((e.atm, e.atm_moves), (25150, 0))

    def test_buffer_edges(self):
        e = engine()
        for spot, atm in ((25150, 25150), (25190, 25150), (25190.05, 25200), (25160, 25200), (25159.95, 25150)):
            e.on_tick(IDX, 0, ltp=spot)
            self.assertEqual(e.atm, atm, spot)

    def test_rows(self):
        e = engine()
        e.on_tick(IDX, 0, ltp=25150)
        self.assertEqual([(r[0], r[1], r[3]) for r in e.rows()], [
            ("ITM 2", 25050, 25250), ("ITM 1", 25100, 25200), ("ATM", 25150, 25150),
            ("OTM 1", 25200, 25100), ("OTM 2", 25250, 25050)])

    def test_subscription_stays_ahead(self):
        e = engine()
        e.on_tick(IDX, 0, ltp=25150)
        self.assertEqual(len(e.keys_to_subscribe()), 18)
        e.on_tick(IDX, 1, ltp=25200)
        self.assertEqual(e.keys_to_subscribe(), [])
        for spot in range(25200, 25700, 10):
            e.on_tick(IDX, 2, ltp=spot)
            e.keys_to_subscribe()
            self.assertTrue(all(r[2] and r[4] for r in e.rows()), spot)


class Prices(unittest.TestCase):
    def test_rounding(self):
        for x, want in ((142.5, 143), (142.45, 142), (143.5, 144), (-5.5, -6), (0.4, 0), (25161.5, 25162)):
            self.assertEqual(round_half_up(x), want)

    def test_one_minute_change(self):
        i = Instrument()
        i.update(0, ltp=100.0)
        i.update(30, ltp=104.0)
        self.assertIsNone(i.change_1m(59))
        self.assertEqual(i.change_1m(60), 4.0)
        i.update(95, ltp=110.0)
        self.assertEqual(i.change_1m(95), 6.0)

    def test_oi_change_3_minutes(self):
        i = Instrument()
        for t in range(0, 301):                         # OI steps up 60,000 once a minute
            i.update(t, oi=500000 + 60000 * (t // 60))
            got = i.oi_change_3m(t)
            self.assertEqual(got, None if t < 180 else 180000, t)
        self.assertLess(len(i.oi_history), 200)

    def test_oi_dash_when_3_minutes_ago_is_missing(self):
        i = Instrument()
        for t in list(range(0, 61)) + list(range(200, 400)):    # feed gap from 60 to 200
            i.update(t, oi=500000 + t)
            got = i.oi_change_3m(t)
            if 275 <= t < 380:
                self.assertIsNone(got, t)
        self.assertEqual(i.oi_change_3m(399), 180)

    def oi_case(self, steps):
        e = engine()
        tick_all(e, 0, at(4, 10, 0))
        for key, o in e.options.items():
            o.oi_history.clear()
            for t in range(0, 181, 60):
                o.update(t, ltp=100.0, oi=900000.0 + steps.get(key, 5000) * (t // 60))
        return e

    def test_inference_seller_market(self):
        msg = "SELLER MARKET - NO FRESH BUY"
        self.assertEqual(self.oi_case({}).inference(180), msg)
        for key in ("TEST|25250CE", "TEST|25050PE"):                # one strike falling or flat
            for step in (-100, 0):
                self.assertEqual(self.oi_case({key: step}).inference(180), "")
        self.assertEqual(self.oi_case({"TEST|25350CE": -100}).inference(180), msg)   # not on screen
        self.assertIsNone(self.oi_case({}).inference(230))              # OI 3m Chg missing

    def test_infer_row_start_end_return(self):
        row, msg = InferRow(), "SELLER MARKET - NO FRESH BUY"
        for h, m, s, rule, want in (
                (10, 15, 0, "", ("", False, None)),
                (10, 16, 0, msg, (msg + "   (since 10:16)", True, "start")),
                (10, 18, 30, msg, (msg + "   (since 10:16, 2 min)", True, None)),
                (10, 18, 40, "", ("Seller market ended 10:18", False, "end")),
                (10, 21, 30, "", ("Seller market ended 10:18", False, None)),
                (10, 21, 40, "", ("", False, None)),
                (10, 25, 0, msg, (msg + "   (since 10:25)", True, "start")),
                (10, 25, 5, "", ("Seller market ended 10:25", False, "end")),
                (10, 26, 0, msg, (msg + "   (since 10:26)", True, "start")),   # back within 3 minutes
                (10, 27, 0, None, ("", False, "lost")),                        # feed down: no claim
                (10, 27, 9, "", ("", False, None))):
            self.assertEqual(row.update(rule, at(4, h, m, s)), want, (h, m, s))

    def test_infer_row_on_screen(self):
        e = self.oi_case({})
        for infer, want in ((("SELLER MARKET - NO FRESH BUY   (since 10:16, 2 min)", True),
                             "SELLER MARKET - NO FRESH BUY   (since 10:16, 2 min)"),
                            (("Seller market ended 10:18", False), "Seller market ended 10:18"), (("", False), "-")):
            lines = plain(build(e, "OK", 0.1, at(4, 10, 3), 180, infer=infer)).split("\n")[3:13]
            self.assertRegex(lines[-1], r"^Infer \| " + re.escape(want) + r" +\|$")
            self.assertEqual(len({len(x) for x in lines}), 1)

    def test_oi_dash_on_screen(self):
        e = engine()
        tick_all(e, 0, at(4, 10, 0))
        self.assertRegex(plain(build(e, "OK", 0.1, at(4, 10, 0), 1)), r"ATM +\| +25,150 \| +100 +\| +- \| +- ")
        for o in e.options.values():
            for t in range(0, 181, 60):
                o.update(t, ltp=100.0, oi=1000.0 + 150000 * (t // 60))
        text = plain(build(e, "OK", 0.1, at(4, 10, 3), 180))
        self.assertIn("+4.5L", text)
        self.assertIn("OI 3m Chg", text)

    def test_screen_rounds_and_has_no_vwap(self):
        e = engine()
        tick_all(e, 0, at(4, 10, 0), 25161.5)
        e.on_tick("TEST|25150CE", 0, ltp=142.5, vwap=136.0)
        text = plain(build(e, "OK", 0.3, at(4, 10, 0), 1))
        self.assertIn("Nifty 25,162", text)
        self.assertIn("05-Jan (Tue)", text)
        self.assertRegex(text, r"ATM +\| +25,150 \| +143 ")
        self.assertNotIn("136", text)

    def test_decode_real_message_format(self):
        got = dict(sw_feed.decode(SimFeed.message(IDX, [IDX, "TEST|25150CE"], 25161.35, 10)))
        self.assertEqual(got[IDX]["ltp"], 25161.35)
        self.assertEqual(set(got["TEST|25150CE"]), {"ltp", "ltt", "vwap", "oi", "volume"})


class Feed(unittest.TestCase):
    def status(self, h, e, t, wall, connected=True):
        return h.evaluate(e, connected, t, wall)

    def test_ok_slow_down_and_gap(self):
        e, h, w = engine(), Health(CFG, EXP), at(4, 10, 0)
        tick_all(e, 0, w)
        for t, want in ((2, "OK"), (3.5, "SLOW"), (10, "SLOW"), (10.1, "DOWN")):
            self.assertEqual(self.status(h, e, t, w + timedelta(seconds=t))[0], want, t)
        self.assertIn("NO DATA", plain(build(e, "DOWN", 11, w, 11)))
        tick_all(e, 25, w + timedelta(seconds=25))
        s, _, events = self.status(h, e, 25, w + timedelta(seconds=25))
        self.assertEqual((s, events[0][0], events[0][1]["seconds"]), ("OK", "gap", 25))
        self.assertIsNone(e.index.change_1m(70))        # history restarted after the gap

    def test_closed_socket_is_down_at_once(self):
        e, h, w = engine(), Health(CFG, EXP), at(4, 10, 0)
        tick_all(e, 0, w)
        self.assertEqual(self.status(h, e, 0.5, w, connected=False)[0], "DOWN")

    def test_nifty_cannot_hide_dead_options(self):
        e, h, w = engine(), Health(CFG, EXP), at(4, 10, 0)
        tick_all(e, 0, w)
        e.on_tick(IDX, 12, ltp=25150, ltt=ms(w))
        self.assertEqual(self.status(h, e, 12, w)[0], "DOWN")

    def test_unstable_then_clean(self):
        e, h, w = engine(), Health(CFG, EXP), at(4, 10, 0)
        t = 0
        for _ in range(3):
            tick_all(e, t, w)
            self.status(h, e, t, w)
            self.status(h, e, t + 1, w, connected=False)
            t += 30
        tick_all(e, t, w)
        self.assertEqual(self.status(h, e, t, w)[0], "UNSTABLE")
        tick_all(e, t + 121, w)
        self.assertEqual(self.status(h, e, t + 121, w)[0], "OK")

    def test_market_hours(self):
        h = Health(CFG, EXP)
        for wall, want in ((at(4, 9, 14), (False, False)), (at(4, 9, 15), (True, True)),
                           (at(4, 15, 35), (False, True)), (at(4, 15, 45), (False, False)),
                           (at(5, 15, 29), (True, True)), (at(5, 15, 30), (False, False)),
                           (at(2, 11, 0), (False, False))):
            self.assertEqual(h.session(wall), want, wall)

    def test_holiday(self):
        e, h = engine(), Health(CFG, EXP)
        tick_all(e, 0, at(1, 15, 29))
        self.assertEqual(self.status(h, e, 1, at(4, 10, 0))[0], "NO TICKS")

    def test_token_rejected_stops_and_never_logs_token(self):
        logged = []
        f = sw_feed.LiveFeed("SECRET", IDX, lambda *a, **k: logged.append((a, k)))
        err = Exception("SECRET in text")
        err.status_code = 401
        f._error(None, err)
        self.assertTrue(f.fatal and f._stop.is_set())
        self.assertNotIn("SECRET", f"{logged}{f.note}{f.fatal}")

    def test_reconnects_and_subscribes_again(self):
        sent, opened = [], []

        class FakeApp:
            def __init__(self, url, header, on_open, on_message, on_error):
                self.on_open, self.on_message = on_open, on_message

            def run_forever(self, **kw):
                self_ctx = kw["sslopt"]["context"]
                assert self_ctx.check_hostname and self_ctx.verify_mode.name == "CERT_REQUIRED"
                opened.append(1)
                self.on_open(self)
                self.on_message(self, b"")

            def send(self, data, opcode):
                sent.append(json.loads(data)["data"]["instrumentKeys"])

            def close(self):
                pass

        with mock.patch("websocket.WebSocketApp", FakeApp), mock.patch.object(sw_feed, "BACKOFF", (0.01,)):
            f = sw_feed.LiveFeed("x", IDX, lambda *a, **k: None)
            f.subscribe(["TEST|25150CE"])
            f.start()
            end = time.monotonic() + 10
            while len(sent) < 3 and time.monotonic() < end:
                time.sleep(0.02)
            f.stop()
            f._thread.join(timeout=5)
        self.assertGreater(len(opened), 1)
        self.assertEqual(sent[-1], [IDX, "TEST|25150CE"])


class Files(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.folder = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def filled(self):
        e = engine()
        tick_all(e, 0, at(4, 10, 0))
        e.on_tick("TEST|25150CE", 0, ltp=142.45, vwap=136.05, oi=5000000.0, volume=77)
        return e

    def test_csv_exact_and_appends_after_restart(self):
        for _ in range(2):
            lg = sw_logger.Logger(self.folder)
            lg.snapshot(self.filled(), at(4, 10, 0, 5))
            lg.close()
        lines = (self.folder / "sw-2027-01-04_data.csv").read_text().splitlines()
        self.assertEqual(lines.count(sw_logger.COLUMNS), 1)
        self.assertEqual(len(lines), 37)
        self.assertIn("2027-01-04T10:00:05+05:30,2027-01-05,25150,25150,25150,CE,142.45,136.05,5000000,77,"
                      "2027-01-04T10:00:00+05:30", lines)

    def test_locked_file_keeps_rows(self):
        real, state = open, {"locked": True}

        def guarded(path, *a, **k):
            if state["locked"] and str(path).endswith("_data.csv"):
                raise PermissionError
            return real(path, *a, **k)

        with mock.patch.object(sw_logger, "open", guarded, create=True):
            lg = sw_logger.Logger(self.folder)
            began = time.monotonic()
            lg.snapshot(self.filled(), at(4, 10, 0))
            self.assertLess(time.monotonic() - began, 0.2)
            time.sleep(1.5)
            self.assertTrue(lg.locked)
            state["locked"] = False
            lg.close()
        self.assertEqual(len((self.folder / "sw-2027-01-04_data.csv").read_text().splitlines()), 19)


class Whole(unittest.TestCase):
    def test_program_runs_on_simulated_feed(self):
        spec = importlib.util.spec_from_file_location("sw_main", HERE / "sw-main.py")
        main = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(main)
        from sw_sim import sim_contracts
        with tempfile.TemporaryDirectory() as d:
            expiry, contracts = sim_contracts()
            e = Engine(CFG, expiry, contracts)
            lg = sw_logger.Logger(Path(d), test=True)
            main.run({**CFG, "csv_every_seconds": 1}, SimFeed(IDX), e,
                     Health(CFG, expiry, always_open=True), lg, test=True, seconds=3.5)
            names = sorted(p.name for p in Path(d).iterdir())
            self.assertEqual(len(names), 2)
            self.assertTrue(all(n.startswith("sw-TEST-") for n in names))
            self.assertIn(e.atm, (25150, 25200))
            self.assertTrue(all(r[2].ltp and r[4].ltp for r in e.rows()))


if __name__ == "__main__":
    unittest.main(verbosity=1)
