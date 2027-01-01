# strikewatch: design (version 1)

Version 1 built 1 Jan 2027. Offline tests pass; the live feed is not yet proven.

## Purpose
Live screen for the moment of trading. Reads and displays only; orders are placed by hand.
Isolated from tradeguide: nothing imported from it, nothing written to it.
No Telegram. VWAP views stay in tradeguide.

## Data
- Upstox Market Data Feed V3 (WebSocket), full mode
- Analytics Token from sw-.env (never committed)
- Nifty spot + CURRENT WEEKLY EXPIRY ONLY (mandatory rule):
  - at every start call GET /v2/option/contract?instrument_key=NSE_INDEX|Nifty 50
    (gives expiry, strike, CE/PE and instrument_key); never hardcode a weekday or date
  - no manual expiry file: tradeguide's data.json is not read
  - if that call fails, use the instrument file
    https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz
  - use the earliest expiry that is today or later (holiday shifts are then handled)
  - on expiry day keep that day's expiry until 15:30 (expiring contracts stop then); afterwards use the next one
  - every subscribed option must carry that one expiry; drop anything else
  - stop with an error if the list cannot be read or the expiry is more than 8 days away
- Market hours (from 7 Dec 2026): Nifty spot 09:15-15:30, options 09:15-15:45, expiring options 09:15-15:30.
  Keep these in sw-config.json, not in code
- Subscribe ATM +/- 4 strikes, CE and PE (18 options + Nifty)
- When ATM moves 2 strikes from the subscribed centre, subscribe the new outer strikes early, so the
  1-minute history is ready before they reach the screen. Keep already subscribed strikes for the day
- Show 2 ITM, 1 ATM, 2 OTM per side
- ATM = spot rounded to 50 at start; afterwards move it only when spot is more than 40 points away
  (ATM 25,150 moves to 25,200 above 25,190, and back only below 25,160). Value in sw-config.json

## Pipeline
WebSocket -> in-memory queue -> processor (latest values)
  -> screen (immediately)
  -> CSV and log writer (every 5 seconds)
No Kafka. A locked file must not stop the screen. Show a warning if the queue grows.

## Screen (command window, up to 4 refreshes a second)
Header: time, expiry date, Nifty, ATM, feed status, last tick age (red after 10 s).
Rows ITM 2, ITM 1, ATM, OTM 1, OTM 2. Columns:
CE: Strike, LTP, 1m change, OI 3m Chg | PE: Strike, LTP, 1m change, OI 3m Chg
All LTPs on screen (options and Nifty) are rounded to the nearest whole number, .5 goes up; 1m change too.
Rounding is display only: calculations use exact prices and the CSV stores exact prices.
Volume is not shown on screen (it is in the CSV).
Arrows show 1-minute direction. OI 3m Chg (1 Jan 2027, replaces change since start) = OI now minus the
captured OI of 3 minutes ago, in lakhs; a dash when that reading is missing. Upstox sends new OI about once a minute.
Turn off QuickEdit in the console window: otherwise one mouse click freezes the screen.

## Inference row (last row of the table)
Rules only when the user asks for them. No beep.
1. (1 Jan 2027) OI 3m Chg above 0 in all 5 CEs and all 5 PEs on screen:
   "SELLER MARKET - NO FRESH BUY". Otherwise "-".
   Not shown when any OI 3m Chg is missing, or the feed is DOWN, CLOSED or NO TICKS.
   While it applies: "(since 10:16, 2 min)". After it ends: "Seller market ended 10:18" for 3 minutes, then "-".
   If the feed is lost, the row goes to "-" at once, without an "ended" note.
   Logged in sw-app.log: event=inference change=start / end / lost.

## Running
On demand with sw-start.bat, stop with Ctrl+C. No scheduler.
Outside market hours: show last values.

## Logs (folder logs/, append on restart)
- time is always full date and time with zone (2027-01-04T10:42:15+05:30), so Loki gets the right time
- the token is never written to any log
- sw-YYYY-MM-DD_data.csv, one row per subscribed strike every 5 s:
  time,expiry,nifty,atm,strike,type,ltp,vwap,oi,volume,last_trade_time
  (vwap is recorded for later comparison, not displayed)
- sw-app.log: connect, disconnect, ATM change, error

## Health and unstable internet (sw_health.py)
Startup check, shown as PASS/FAIL; stop on any FAIL except Grafana:
  token readable and accepted; internet and Upstox reachable; current expiry found;
  logs folder writable; PC clock close to exchange time; sw-alloy/Loki reachable (warning only)
  token expiry read from the token itself: warn from 15 days before (currently 1 Jan 2028)
While running (Nifty and the ATM options are timed separately and the worse one counts,
because fast Nifty ticks would otherwise hide a dead option feed):
- OK: last tick under 3 s old
- SLOW (yellow): 3 to 10 s
- DOWN (red): over 10 s or socket closed; show NO DATA, old prices greyed
- Reconnect automatically after 1, 2, 4, 8, then every 15 s, and subscribe again.
  Own WebSocket connection with certificate checking on: the Upstox SDK's streamer turns checking off.
  The SDK is used only to decode messages
- After reconnect: recompute ATM; 1m change stays blank until 60 s of new data
- 3 or more drops in 10 minutes: show UNSTABLE until 2 clean minutes
- Missed data is not filled in; each gap is written to sw-app.log with start, end, length
- Heartbeat line in sw-app.log every 60 s (status, ticks per minute, reconnects today)
- Thresholds apply in market hours only, and are adjustable in sw-config.json

## Grafana (phase 1)
logs/ -> sw- Alloy (own container) -> existing Loki -> existing Grafana on port 3000
- Seen 1 Jan 2027: Grafana and Loki (http://loki:3100) already run and already collect
  tradeguide's asgboom.log and tradelogger.log. Reuse them; do not change that setup.
- Existing containers (compose project tradeguide-sre): grafana 11.2.2 (3000), alloy 1.4.2 (12345), loki 3.1.1 (3100)
- sw-alloy: same image grafana/alloy:v1.4.2, sends to http://host.docker.internal:3100/loki/api/v1/push,
  UI on 127.0.0.1:12346, mounts strikewatch logs/ read-only
- sw-alloy uses the time in each row, and keeps its read position in a Docker volume (no duplicates)
- For review and health, not for the trading moment (a few seconds behind)
- Panels: feed errors and gaps, Nifty and ATM CE/PE premium
- No Prometheus for now
- One Grafana only: tradeguide dashboards can join it later
- New ports, if any, bound to this PC only
- strikewatch must run normally when Docker is off

## Testing
1. Offline: sw-start.bat test - simulated prices, TEST in the header, separate sw-TEST-... files
2. Connection: sw-start.bat check - token, expiry, strikes, logs, Loki; PASS/FAIL, then exit
3. Live, market hours: compare with the broker screen, Wi-Fi off for 20 s, logs visible in Grafana

## Files
sw-start.bat (live | check | test), sw-main.py, sw_feed.py (token, contracts, live feed),
sw_engine.py (latest values, ATM, 1m change), sw_health.py, sw_screen.py, sw_logger.py,
sw_sim.py and sw_tests.py (offline test), sw-config.json, sw-requirements.txt, sw-.env,
sw-docker-compose.yml, sw-config.alloy, sw-dashboard.json, sw-design.md
Imported Python modules use "sw_" because a hyphen is not valid in an import.
