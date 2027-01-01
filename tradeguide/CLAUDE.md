# tradeguide — project guide for AI assistants (Claude, ChatGPT, others) and new developers

Last updated: 10 Oct 2026. Owner: ganesh2soft (GitHub repo `PythonWSOct24`, this folder = `tradeguide/`).
Read this whole file before changing anything. It explains what the app does, where every file lives,
how data flows, and the rules that must not be broken.

---

## 1. What this project is

tradeguide is a **Python Flask app** that collects Indian market data from the **Upstox API (v2)** every
5 minutes during market hours and turns it into analysis for an **intraday Nifty 50 option buyer**
(buys CE/PE, does not sell options).

It produces:
- JSON snapshots (indices, sectors, top stocks, option VWAP breadth, PCR/trend, premium) in `json_output/`
- the full option chain (3 expiries) and Nifty futures as JSON Lines files in `db_migrate_json/`
- strike-wise OI lines in `tradelogger.log`
- **Telegram alerts** to the friend's "ASG" group: entry alerts (`tg_alerts.py`) and index move alerts (`asgboom.py`)
- a web dashboard (Flask templates) and JSON APIs for an Angular frontend (`ng-futopt`, separate repo/folder)

There is **no database**. MySQL was removed on 10 Oct 2026; all storage is files (JSON / JSONL / logs).

Platform: Windows PC, Python virtualenv `tg-flask-venv`, timezone IST (Asia/Kolkata).
Market hours: 09:15–15:30 IST, Monday–Friday.

---

## 2. How to run

```
cd D:\PythonWSOct24\tradeguide
tg-flask-venv\Scripts\activate
python app.py                       # Flask on http://127.0.0.1:5000
```
1. Open http://127.0.0.1:5000 and log in to Upstox (the `/authorize` → Upstox login → `/callback` flow).
   The access token is kept in the Flask session; it is valid for one day, so log in every morning.
2. After login the scheduler (`scheduler.py`) starts and calls `startrecord()` at fixed times.
3. In a second terminal: `python asgboom.py` (Telegram move alerts, 09:17–15:12). `--dry-run` prints only.
4. Status at any time (read-only, never calls Upstox): `python tg_status.py` (or `tg_status.bat`).
   Flags: `--oi`, `--sec`, `--vwap`, `--all`, `--date YYYY-MM-DD`, `--time HH:MM`.
5. After 15:35: run `standalone_archive_script.bat` (archives today's JSON, then storage roll + retention).

---

## 3. Folder map

```
tradeguide/
├── app.py                    Flask app: routes, all data-collection functions, startrecord()
├── scheduler.py              5-min scheduler (times list, job() -> startrecord)
├── upstoxapiservices.py      thin wrappers around the Upstox SDK/REST (quotes, option chain, orders)
├── tokengen.py               Upstox OAuth code -> access token   (contains API secret: never print/share)
├── logoutuser.py             Upstox logout
├── optvwap.py                option VWAP breadth logic (5 CE + 5 PE) -> json_output/optvwap.json
├── tg_alerts.py              entry alerts (CE / PE / reversal / sideways) -> Telegram via asgboom.send
├── tg_status.py / .bat       one-shot status summary for humans and AI assistants (read-only)
├── asgboom.py                separate process: Nifty / BankNifty / Midcap move + divergence alerts -> Telegram
├── asgboom.env               Telegram bot token + chat id            (SECRET: never open, print or commit)
├── asgboom.env.example       template for asgboom.env (safe)
├── archive_json.py           moves each day's JSON entries into json_output/archive/<date>/
├── standalone_archive_script.bat  end-of-day: archive_json.py + db_migrate_json/retention.py
├── clearstaledata.py         removes stale expiry entries from trend.json
├── data.json                 current expiries + futures instrument key (edit weekly, see §6)
├── symbolnamemapping.json    instrument key <-> symbol names
├── tg_nifty_sec.json         config: sectors / heavyweights tracked for tg-nifty-sec (weights, keys)
├── tg_opt_vwap.json          config: optvwap settings (read every run, no restart needed)
├── ASGBOOM.md, ASGBOOM_NiftyvsBN.md   older notes on ASGBOOM (project notes are the latest)
├── tradelogger.log           main app log (also holds strike-wise OI blocks from fewstrikes())
├── opt_fut_entry_logger.log  log of every option-chain / futures file write (db_migrate_json)
├── asgboom.log               ASGBOOM + tg_alerts "Sent:" lines (fresh from 12 Oct 2026)
├── json_output/              5-minute snapshot files (see §5)
│   └── archive/<YYYY-MM-DD>/ one folder per past trading day
├── db_migrate_json/          option chain + futures storage, replaces MySQL (see §5)
├── templates/, static/       Flask HTML pages (mainboard, options_analysis, optionchainlive, ...)
├── tgrepo/                   research data: Nifty/BN/VIX 5-min history (xlsx/csv), backtests, due_levels.json
├── charts/, Claude outputs/  generated images (analysis output, not used by the app)
├── asgboom_old/              ASGBOOM log/state up to 9 Oct 2026 (kept for reference)
├── claude_bak_del_later/     backups made by AI assistants: <date>/<file>.bak_<reason>; reference/ = NSE contract list
├── _to_delete/               old MySQL code (db_config.py has a plain-text DB password: never open/print)
└── tg-flask-venv/            Python virtualenv (do not edit)
```
Git ignores: `*.log`, `__pycache__/`, `_to_delete/`, `claude_bak_del_later/`, `db_migrate_json/Archived_All/`.

---

## 4. The 5-minute cycle — `startrecord()` in app.py

Scheduler times (IST): 09:11, 09:16, then every 5 minutes 09:21 … 15:41 (14:40 instead of 14:41).
The list in `scheduler.py` may also contain night "test" slots (00:40, 01:00, 02:10 …) used for testing
outside market hours; they run on the last available (Friday-close) data.

Each run, in order (each step has its own try/except so one failure does not stop the rest):

| Step | Function | Output |
|---|---|---|
| 1 | `indiavixcalc` | India VIX → `json_output/trend.json` |
| 2 | `findbanktop`, `findniftytop`, `findmidcaptop` | `banktop5.json`, `niftytop10.json`, `midcaptop5.json` |
| 3 | `findpremium` | `premium.json` |
| 4 | `mainindexfun` | `mainindex.json` (Nifty 50, Bank Nifty, Midcap Select LTP) |
| 5 | `sectorsfun` | `sectors.json` (config `tg_nifty_sec.json`) |
| 6 | `optvwapfun` (uses `optvwap.py`) | `optvwap.json` (config `tg_opt_vwap.json`) |
| 7 | `fewstrikes` | strike-wise OI (ATM ±400) written to `tradelogger.log`; `covering.json` |
| 8 | `tg_alerts.live()` | Telegram entry alerts; state in `json_output/tg_alerts_state.json` |
| 9 | option chain for expiry1/2/3 → `processpcr` | PCR/trend → `trend.json`; full chain → `db_migrate_json` (`write_optionchain`) |
| 10 | Nifty futures quote | `db_migrate_json` (`write_futures`) |

`asgboom.py` is NOT called by startrecord; it runs on its own and polls `json_output/mainindex.json` every 30 s.

---

## 5. Data files

### json_output/ (today's snapshots; each file is a JSON list, one entry per run)
| File | Content | Main readers |
|---|---|---|
| mainindex.json | Nifty 50 / Bank Nifty / Midcap LTP per run (`timestamp`, `main_index[]`) | asgboom, tg_status, dashboard |
| trend.json | PCR sets per expiry, India VIX | /api/trend, tg_status |
| sectors.json | sector indices + heavyweights | tg-nifty-sec, tg_status --sec |
| optvwap.json | per-strike option price vs VWAP, CALL ok / PUT ok / REVERSAL verdicts | tg_alerts, tg_status --vwap |
| covering.json | short-covering data near ATM | tg_alerts, dashboard |
| niftytop10.json, banktop5.json, midcaptop5.json | top constituents | dashboard APIs |
| premium.json, nifty5min.json | option premium samples, Nifty 5-min OHLC | dashboard APIs |
| status_latest.txt | full `tg_status --all` text, rewritten at the end of every 5-min run (`write_status_latest()` in app.py) — the friend uploads it to ChatGPT (browser) for analysis | ChatGPT, humans |
| options_api.json | copy of the last `/api/options` response (calls/puts, 3 expiries) — for the Angular rewrite | Angular (future) |
| tg_alerts_state.json | alert state (open alerts, cooldowns) | tg_alerts |
| history_market_cues.json | daily news-based market bias history (separate "market-cues" analysis; never uses Upstox data) | AI assistant |
| archive/<date>/ | past days, same file names | tg_status --date, backtests |

### db_migrate_json/ (option chain + futures, JSON Lines = one JSON object per line, append-only)
```
Current_Expiry/NIFTY/options_<expiry1>/<date>.jsonl   all strikes of the nearest expiry, one line per run
Next_Expiry/NIFTY/options_<expiry>/<date>.jsonl       expiry2 and expiry3
Current_Expiry/NIFTY/futures/<SYMBOL>.jsonl           one file per futures contract (e.g. NIFTY26OCTFUT)
Archived_All/...                                      expired data (git-ignored)
```
- Option line: `{ts, ul, expiry, spot, pcr, cols, rows}`; `cols` = `strike, c_oi, c_oi_prev, c_vol, c_ltp, c_iv, p_oi, p_oi_prev, p_vol, p_ltp, p_iv`; `pcr` = total put OI / total call OI.
- Futures line: `{ts, symbol, key, last_price, average_price, oi, volume, total_buy_quantity, total_sell_quantity, result, src_ts}`.
- Code: `db_migrate_json/jsonl_store.py` — writers `write_optionchain`, `write_futures`; readers `getopt(expiry)`, `getfut()` (same shape the old MySQL readers returned; app.py imports it as `db_read`); `roll()` moves folders when the expiry in data.json changes; `retention()` deletes options older than 21 days after expiry and futures older than 92 days.
- Test: `python db_migrate_json/test_jsonl_store.py` (uses a temp folder, prints ALL PASS).

### Logs
- `tradelogger.log` — app log + OI blocks. `opt_fut_entry_logger.log` — one line per file write (`OPT NIFTY <exp> strikes=.. spot=.. pcr=..`, `FUT ...`, `ROLL`, `RETENTION`). `asgboom.log` — `Sent:` lines for every Telegram message.

---

## 6. Weekly / daily maintenance
- **Every morning:** start app.py, log in to Upstox, start asgboom.py.
- **After each weekly expiry (Tuesday):** update `data.json` (`expiry1`, `expiry2`, `expiry3`; `instrumentkey` when the futures contract changes). The storage roll happens automatically on the next write.
- **After 15:35:** `standalone_archive_script.bat`.
- **Monthly:** refresh weights in `tg_nifty_sec.json` from the NSE Nifty 50 factsheet.

---

## 7. Alert logic (summary)

**tg_alerts.py** (entries only 09:21–14:45, sideways until 15:00; never sends alerts older than 10 min)
- CE SETUP: optvwap "CALL ok" confirmed (2 runs) + Bank Nifty above its 09:16 value + put writing ≥ 40 lakh in 30 min at strikes ≤ spot+50. No VIX check for CE since 15 Oct 2026 (VIX usually stays flat or falls in a bullish market); REVERSAL UP shares this switch.
- PE SETUP: mirror image (PUT ok, BN below 09:16, VIX ≥ 09:16, call writing ≥ 40 lakh at strikes ≥ spot−50).
- Late VIX confirm (12 Oct 2026): if PUT ok was confirmed but only VIX (below its 09:16 value) blocked the setup, the PE SETUP is sent as soon as VIX >= its 09:16 value while PUT ok is still on (once per streak). Since 15 Oct this applies to PE only.
- REVERSAL: optvwap verdict "REVERSAL UP/DOWN – confirmed". NEAR WALL warning only while an alert is open and in profit.
- Stop / target = nearest of the two biggest OI walls; stop checked on 5-min close; 30-min cooldown; one open alert per side.
- Sideways: `sideways-alert-covering` and `sideways-covering-wall-broken` (naming rule: `sideways-alert-<approach>`, `sideways-<approach>-wall-broken`).
- 30 Dec 2026 (user): tg_alerts sends "WAITING FOR VIX CONFIRM (PE)" (yellow) once per PUT ok when every PE SETUP check passes except VIX >= 09:16 (VIX_WAIT_MSG; False = off). Information only; the VIX rule and all other alerts are unchanged.
- 30 Dec 2026 (user): optvwap.py verdicts now read "Pullback - NOT confirmed (Direction Uncertain)" / "Bounce - NOT confirmed (Direction Uncertain)" (words only; code matches with startswith).
- 22 Oct 2026 additions: PULLBACK WARNING (yellow) / BOUNCE WARNING when the optvwap verdict turns "Pullback - NOT confirmed" / "Bounce - NOT confirmed" while a CE / PE alert is still open (until 15:15); SELLER ZONE (black) after 2 runs of "Both sides below VWAP - premium decay" (09:21-15:00, once per streak) with 3 points for an option buyer; REVERSAL alerts carry a return-arrow mark. Colours: green CE, red PE, yellow warning, black seller zone, white sideways.
- 26 Oct 2026: previous-day levels (blue). NEAR PREV HIGH / NEAR PREV LOW when Nifty is within 25 pts of the previous session's high / low (re-armed after a 60-pt move away); PREV HIGH / PREV LOW BROKEN after one 5-min close at least 12 pts beyond (user rule 26 Oct; once per day); 09:16-15:15. Levels come from tradeguide's own optvwap/nifty5min data for the previous session (the message says when that data stopped early); `PREV_HL_OVERRIDE` in CFG can set them by hand.
- 26 Oct 2026 (user rule) LEVEL GATE: no CE SETUP while Nifty is within 25 pts of yesterday's high, no PE SETUP within 25 pts of yesterday's low, unless that level is already broken (one 5-min close 12+ pts beyond). If only the level blocked it, the setup is sent after the level breaks while CALL ok / PUT ok is still on. Setup messages show 'Prev day H / L'. Replay 5-26 Oct: blocked 3 losing setups (7 Oct PE, 19 Oct CE, 26 Oct PE), 1 winner (13 Oct 14:40 CE), and delayed 2 winners by one run (6 Oct, 15 Oct CEs).
- 26 Oct 2026 (user): Telegram shows REVERSAL UP / DOWN as 'REVERSED! NOW TO NORTH' / 'REVERSED! NOW TO SOUTH' (display only; internal names, state and replay keep REVERSAL UP / DOWN).
- 23 Dec 2026 (user) CHOPPY DAY (yellow): on the first run at / after 10:16 (`CHOP_AT`), once a day, if OptVWAP swapped between the CE and PE side 2+ times (`CHOP_SWAPS`) since 09:21. Side = 3+ strikes of one type above VWAP and none of the other; neutral runs are skipped. Late start (first run after 09:31): checked after 55 min of runs; after a gap: on the next run; never after 11:16 (`CHOP_LATEST`). Warning only, no other alert changes (34 days replayed, 0 different).
- 24 Dec 2026 (user): CHOPPY message reads 'CHOPPY START, NOW STEADY ON CE / PE SIDE' when the last swap is 30+ min old and that side is still on (`CHOP_STEADY`).
- 24 Dec 2026 (user): PE SETUP allows Bank Nifty up to 0.25% above its 09:16 value (`BN_TOL_PE`; was 0.15). CE stays at 0.15% below (`BN_TOL_PCT`). REVERSED! NOW TO SOUTH carries a 'Weak so far' line (`SOUTH_NOTE`; '' = off).
- 24 Dec 2026 (user) NIFTY BOX (yellow, 'WARNING: NIFTY STUCK IN BOX. NO FRESH TRADE'): once per box, when Nifty stayed within 70 pts for 45 min (`BOX_PTS`, `BOX_MIN`; 0 = off), until 14:45. Gives the break points: box high + 10 / low - 10 (`BOX_BUFFER`) on a 5-min close. BOX BROKEN UP (green) / DOWN (red) is sent once on the break. After a break a new box needs a fresh 45 min. Boxes are numbered per day (Box 1, Box 2, ...); 'DANGER: CASCADING BOXES FOUND. CHK MANUAL' when half or more of a new box (`BOX_OVERLAP`) lies inside an earlier box; a break message says so when Nifty is still inside an earlier box. Warning only, no other alert changes (35 days replayed).
- Settings are in the `CFG` dict at the top of tg_alerts.py.

**asgboom.py** (09:17–15:12)
- Initial alert at 09:17 with spot of Nifty / BN / Midcap.
- BIG move: index moves ≥ Nifty 75 / BN 200 / Midcap 60 points **within 15 minutes** (vs the 15-min low/high); window restarts after each alert.
- Nifty vs Bank Nifty divergence / re-convergence alert (BN expected ≈ 2.6 × Nifty move; alert at gap ≥ 250, re-converged < 100).
- Due-level alerts are switched OFF (`SHOW_LEVELS = False`, since 10 Oct 2026); the code stays.
- Message format: `ASGBOOM | Alert Time 10:06 | NIFTY BIG move -79` + one line of spots.

---

## 8. Web routes (Flask)
Pages: `/`, `/mainboard`, `/options_analysis.html`, `/optionchainlive`, `/capturedata.html`, `/feedindicators`, `/orders`, `/positions`, `/login`, `/logout_user`.
JSON APIs (used by the Angular app): `/api/trend`, `/api/options`, `/api/futures`, `/api/getmainindex`, `/api/gettopnifty10`, `/api/gettopbank5`, `/api/gettopmidcap5`, `/api/getpremium`, `/api/getniftyhl`, `/api/get-expiry-dates`, `/data.json`, `/api/postorder/orderitems` (POST, places orders — do not call in tests).

---

## 9. Rules for any AI assistant or developer (must follow)

1. **Secrets — never open, print, copy or commit:** `asgboom.env`, `tokengen.py` (API secret), `_to_delete/db_config.py` (DB password), Upstox access tokens, `readme.md` login URLs. When showing log lines, filter out lines containing token, secret, authorization, bearer or `code=`.
2. **Backups:** before editing a file, copy it to `claude_bak_del_later/<YYYY-MM-DD>/<file>.bak_<reason>`. Never create `.bak` files next to the code. Never delete files; move unwanted files into `claude_bak_del_later/` and tell the owner.
3. **No database.** Do not add MySQL/SQLAlchemy back. Store data as JSON / JSONL in the existing folders.
4. **Do not break the 5-minute cycle:** every new step inside `startrecord()` gets its own `try/except` that logs the error and continues. Keep the same function signatures and file names; tg_status, tg_alerts, asgboom and the skills read them.
5. **Read-only analysis by default.** Status/analysis tasks read files only; never call Upstox order APIs or `/api/postorder/...`.
6. **Telegram:** do not send test messages to the ASG group without the owner's OK; use `--dry-run`.
7. **Restart needed:** changes to `app.py`, `scheduler.py`, `tg_alerts.py` need a Flask restart; `asgboom.py` changes need an asgboom restart; `tg_*.json` configs are read every run.
8. **Market-cues** (news-based bias, `history_market_cues.json`) must stay independent: it uses websites only, never Upstox/tradeguide data.
9. **Time zone:** all times are IST. When checking "is the app alive", the latest `mainindex.json` timestamp should be ≤ 11 minutes old during market hours.
10. Trading output is information, not financial advice. The owner/friend decides trades.

---

## 10. Quick health check (for any assistant)
```
python tg_status.py                       # summary: last run, errors, PCR, sectors, optvwap, alerts
tail opt_fut_entry_logger.log             # option/futures writes every 5 min
python -c "import json;print(json.load(open('json_output/mainindex.json'))[-1]['timestamp'])"
```
Healthy = last run within 11 minutes (market hours), `errors 0`, three OPT lines + one FUT line per run.

---

## 11. Pending / planned
- Rewrite the Angular (`ng-futopt`) pages to read the new JSON files (`options_api.json`, `db_migrate_json`) instead of the old MySQL-based APIs.
- Optional: tg_status / tg_alerts to read OI from `db_migrate_json` instead of parsing `tradelogger.log`.
- Optional: remove Flask-SQLAlchemy / PyMySQL from `requirements.txt` (file is UTF-16 encoded).

- 28 Oct 2026 (user): tg_alerts today's high / low filter. No fresh CE SETUP within 25 pts below today's high, no fresh PE within 25 pts above today's low (CFG TODAY_NEAR=25; applies to the first-run, late-VIX and prev-level-release paths). Counts only when that high / low was made 15+ min earlier (TODAY_HL_AGE=15) so a fresh breakout to a new high is not blocked; TODAY_HL_AGE=0 = strict rule (replay: strict blocked 9 sent setups, 7 of them winners incl. 08, 13, 23 Oct). Open CE / PE is not cancelled; instead WARN alert 'CAUTION! NEAR TODAY HIGH. QUIT CE' / 'CAUTION! NEAR TODAY LOW. QUIT PE', re-armed after 40 pts away (TODAY_REARM). Backup claude_bak_del_later/2026-10-28/tg_alerts.py.bak_todayhl. Restart Flask after changes.
- 28 Oct 2026 (user, later): TODAY_NEAR changed 25 -> 15 pts (backup .bak_near25). Replay 5-28 Oct with age 15: no setup changed; 3 CAUTION alerts (22 Oct 11:11 good exit, 6 Oct and 8 Oct early exits). Strict (age 0) at 15 pts still removed 9 sent setups, 7 winners.
- 28 Oct 2026 (user, final): TODAY_NEAR back to 25 pts (15 tested). Near today's high / low: no fresh CE / PE SETUP; open CE / PE gets the CAUTION alert. Age rule TODAY_HL_AGE=15 kept.
- 28 Oct 2026 (user): ace_levels.py tracks Senthil's ACE MASTERLEVEL levels. app.startrecord calls ace_levels.capture(access_token) every run; after 09:20:30 it fetches once per day (retries next run if it fails) the exact 09:15 5-min Nifty candle (Upstox v3 5-min, fallback v2 1-min x5) and the previous day's 15:10 candle close (ACE ref close), 15:25 candle O/C (Concept 2) and H/L -> json_output/ace_levels.json. tg_status prints an 'ACE    :' line (ET, running 50%/75%, EET). EET needs Senthil's liquidity: set ace_levels.SETTINGS LIQ_MODE/LIQ_VALUE (unknown yet; ~121 back-solved for 28 Oct). No new schedule times added (09:15/09:20 runs would delay 09:16/09:21). Backups app.py.bak_ace, tg_status.py.bak_ace in claude_bak_del_later/2026-10-28.
- 28 Oct 2026 (user rule): ACE levels/alerts are NEVER sent to Telegram (ASG group). ace_levels output only in tg_status / check now; do not wire ACE into tg_alerts or asgboom sends - experiments on ACE logic must not confuse Senthil in Telegram.
- 30 Oct 2026 (user): tg_alerts target touched between runs now counts. open_side stores hi0/lo0 (day high/low when the alert fired); a CE target counts as hit when today's running high makes a NEW high above hi0 and >= target (PE mirror with day low). Fixes 30 Oct 10:46 REVERSAL UP blocked by the 09:36 CE whose 23,000 target was only touched intrabar. Replay 5-30 Oct: only change in setups/reversals = 30 Oct 10:46 REVERSAL UP now sent (+90); some pullback/bounce warnings and one CAUTION after an intrabar target are no longer sent (6, 9, 12 Oct). Backup tg_alerts.py.bak_tgttouch in claude_bak_del_later/2026-10-30. Restart Flask.
- 23 Dec 2026 (user): tg_alerts SETUP CANCELLED / BACK ON. If CALL ok (PUT ok) switches off within CANCEL_MIN=15 min of a sent CE (PE) SETUP, a yellow 'CE/PE SETUP CANCELLED' is sent once; while cancelled, PULLBACK / BOUNCE / CAUTION / NEAR WALL messages for that setup stop. If the signal returns while the setup is still open (stop / target not hit) and BN, VIX (PE) and level checks pass, 'CE/PE SETUP BACK ON' is sent once. Which SETUPs / REVERSALs are sent is unchanged (replay of 30 days, 5 Oct-23 Dec: 0 days differ). 11 cancels in that replay: Nifty was further against the setup 60 min later in 6, recovered in 5 -> it is a heads-up, not a proven exit rule. CANCEL_MIN=0 turns it off. Two-run confirmation was also tested and NOT added: 36 setups +628 Nifty pts vs 30 setups +621. Backup claude_bak_del_later/2026-12-23/tg_alerts.py.bak_cancel. Restart Flask.
- 23 Dec 2026 (user): REVERSED! NOW TO NORTH / SOUTH message adds a line "PUT ok still on: not confirmed by premiums." (CALL ok for SOUTH) when the opposite signal is on in that run. Wording only: 0 of 30 replayed days change any alert. Replay of 14 REVERSED alerts: 6 mixed (2 target, 4 stop), 8 clean (3 target, 4 stop, 1 neither). Backup claude_bak_del_later/2026-12-23/tg_alerts.py.bak_revmix. Restart Flask.
