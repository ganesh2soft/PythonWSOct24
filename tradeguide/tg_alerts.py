"""tg_alerts.py - entry alerts for an option buyer, built on tradeguide's own files (read-only).

Signals (evaluated on every 5-min optvwap snapshot, entries only 09:21-14:45):
  CE SETUP   : CALL ok just confirmed (optvwap, 2 runs) AND BN above its 09:16 value (VIX check OFF for CE since 15 Oct 2026)
               AND put writing >= MIN_WRITE lakh in the last 30 min at strikes <= spot+50
  PE SETUP   : mirror (PUT ok, BN below 09:16, VIX >= 09:16, call writing >= MIN_WRITE at strikes >= spot-50)
  LATE VIX   : (12 Oct 2026) if CALL ok / PUT ok was confirmed but only VIX blocked it, alert the setup as soon as
               VIX >= its 09:16 value while CALL ok / PUT ok is still on (once per streak).
  REVERSAL   : optvwap verdict turns "REVERSAL UP/DOWN - confirmed"; the message adds a warning line when the opposite
               signal (PUT ok for UP, CALL ok for DOWN) is still on (23 Dec 2026, user)
  NEAR WALL  : after a CE (PE) alert, spot within WALL_NEAR pts of a call (put) wall that is still growing -> book/trail
  PULLBACK / BOUNCE WARNING (22 Oct 2026): while a CE (PE) alert is still open, optvwap verdict turns
               "Pullback - NOT confirmed" ("Bounce - NOT confirmed") -> yellow warning (watch the stop, no new entry)
  SELLER ZONE (22 Oct 2026): verdict "Both sides below VWAP - premium decay" for SZ_RUNS consecutive runs
               (09:21-15:00) -> black note with 3 points for an option buyer; once per streak
  PREV-DAY LEVELS (26 Oct 2026): NEAR PREV HIGH / NEAR PREV LOW when Nifty is within PREV_NEAR pts of the
               previous session's high / low (re-armed after moving PREV_REARM pts away); PREV HIGH / PREV LOW BROKEN
               after PREV_BREAK_RUNS 5-min close(s) at least PREV_BREAK_PTS pts beyond it (user rule 26 Oct: one close,
               12 pts; once per day). Blue mark. 09:16-15:15.
  TODAY H/L (28 Oct 2026, user rule): no fresh CE SETUP within TODAY_NEAR (25) pts of today's high, no fresh PE within 25 pts
               of today's low (only when that high / low was made TODAY_HL_AGE=15+ min earlier, so a fresh breakout is not blocked;
               set TODAY_HL_AGE 0 for the strict rule). An already-open CE / PE is never stopped: instead a yellow
               'CAUTION! NEAR TODAY HIGH. QUIT CE' / 'CAUTION! NEAR TODAY LOW. QUIT PE' is sent (re-arms after 40 pts away).
  CANCELLED (23 Dec 2026, user): CALL ok (PUT ok) switches off within CANCEL_MIN minutes of a sent CE (PE) SETUP ->
               yellow 'CE SETUP CANCELLED' / 'PE SETUP CANCELLED', once per setup. It does not change which setups are sent;
               after it, no PULLBACK / BOUNCE / CAUTION / NEAR WALL messages for that setup. If CALL ok (PUT ok) returns while the
               setup is still open (stop / target not hit), 'CE SETUP BACK ON' / 'PE SETUP BACK ON' is sent once and those resume.
  CHOPPY DAY (23 Dec 2026, user): at CHOP_AT (10:16) a yellow note, once a day, if OptVWAP swapped between the CE and PE side
               CHOP_SWAPS (2) or more times since 09:21. Late start or gap: checked after 55 min of runs, at CHOP_LATEST (11:16) the latest. Warning only; no other alert is blocked or changed.
  NIFTY BOX (24 Dec 2026, user): yellow warning, once per box, when Nifty stayed within BOX_PTS (70) for BOX_MIN (45) minutes; gives the
               upper / lower break points (box high + 10 / low - 10, on a 5-min close). BOX BROKEN UP (green) / DOWN (red) once when that happens.
               Boxes are numbered (Box 1, Box 2, ...). CASCADING BOXES: half or more of a new box (BOX_OVERLAP) lies inside an earlier box of the day.
               Information only; no other alert is blocked.
  LEVEL GATE (26 Oct 2026, user rule): no CE SETUP while Nifty is within PREV_NEAR pts of yesterday's high, and no
               PE SETUP within PREV_NEAR pts of yesterday's low, unless that level is already broken. If only the level
               blocked it, the setup is sent once the level breaks (one 5-min close 12+ pts beyond) while CALL ok / PUT ok is still on.
Colours (22 Oct 2026): green CE, red PE, green/red + return arrow for REVERSAL, yellow warning, black seller zone, white sideways.
Each alert carries: stop = opposite OI wall, target = next wall, ATM premium, Rule C gap label.
One alert per signal; same type not repeated within COOLDOWN minutes.

Usage:
  python tg_alerts.py --replay 2026-10-06 2026-10-07 ...   # what would have fired + outcome (no sending)
  python tg_alerts.py --live                               # evaluate today, send NEW alerts via asgboom.send (Telegram)
  python tg_alerts.py --live --dry-run                     # same, print instead of send
State of sent alerts: json_output/tg_alerts_state.json. Never prints tokens/secrets.
"""
import json, os, re, sys, datetime

BASE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(BASE, 'json_output')
CFG = {'MIN_WRITE': 40.0, 'WALL_NEAR': 15, 'COOLDOWN': 30, 'ENTRY_FROM': '09:21', 'ENTRY_TO': '14:45',
       'BN_TOL_PCT': 0.15,        # CE: BN may be up to 0.15% below its 09:16 value
       'BN_TOL_PE': 0.25,         # PE: BN may be up to 0.25% above its 09:16 value (24 Dec 2026, user; was 0.15)
       'SOUTH_NOTE': '\u26A0\uFE0F Weak so far: 0 of 4 worked (5 Oct - 23 Dec). Not an entry signal.',   # 24 Dec 2026 (user): added to REVERSED! NOW TO SOUTH; '' = off
       'VIX_FILTER_CE': '--vix-ce' in sys.argv,   # 15 Oct 2026 (user): VIX not required for CE (VIX stays flat/falls in rallies); --vix-ce turns it back on
       'VIX_FILTER_PE': True,
       # sideways (failed covering) settings
       'COV_PCT': 5.0,            # covering event: near-price OI (+-100 pts) falls >= 5% in 5 or 15 min
       'COV_BACK': 0.98,          # failed: covered OI back to >= 98% of its pre-covering level within 30 min
       'SW_GROW': 5.0,            # both walls grow >= 5 lakh in 15 min (calls above, puts below)
       'SW_RANGE': 50,            # Nifty 30-min range <= 50 pts
       'SW_LOOKBACK': 45,
       'SW_MAX_WIDTH': 100,       # floor-to-ceiling walls at most 100 pts apart
       'SW_END': '15:00',         # no new sideways alert after 15:00 (user, 9 Oct)
       'SW_BREAK_RUNS': 2,
       'SZ_RUNS': 2,              # 22 Oct 2026: seller-zone note after 2 consecutive runs
       'WARN_TO': '15:15',
       'PREV_NEAR': 25,           # 26 Oct 2026: alert when Nifty is within 25 pts of yesterday's high / low
       'PREV_REARM': 60,          # re-arm the near alert after Nifty moves 60 pts away from the level
       'PREV_BREAK_RUNS': 1,      # 26 Oct 2026 (user): broken = one 5-min close ...
       'PREV_BREAK_PTS': 12,      # ... at least 12 pts beyond the level
       'TODAY_NEAR': 25,          # 28 Oct 2026 (user): no fresh CE within 25 pts of today's high / PE within 25 pts of today's low (15 tested, user kept 25)
       'TODAY_REARM': 40,         # re-arm the CAUTION once Nifty is 40+ pts away from today's high / low again
       'TODAY_HL_AGE': 15,        # today's high / low counts as 'nearby' only if it was made 15+ min ago (a fresh breakout to a new high is not blocked); 0 = always
       'VIX_WAIT_MSG': True,      # 30 Dec 2026 (user): tell the trader when only VIX is missing for a PE SETUP; False = off
       'CANCEL_MIN': 15,          # 23 Dec 2026: send SETUP CANCELLED only if CALL ok / PUT ok goes off within 15 min of the setup; 0 = off
       'CHOP_AT': '10:16',        # 23 Dec 2026 (user): choppy-day check on the first run at / after this time; '' = off
       'CHOP_SWAPS': 2,           # ... warn if OptVWAP swapped between the CE and PE side at least this many times since 09:21
       'CHOP_STEADY': 30,         # 24 Dec 2026 (user): last swap 30+ min ago and that side still on -> 'CHOPPY START, NOW STEADY' wording
       'CHOP_LATEST': '11:16',    # late start / gap: the check may move later, but never after this time
       'BOX_MIN': 45,             # 24 Dec 2026 (user): box = Nifty stayed within BOX_PTS for BOX_MIN minutes; 0 = off
       'BOX_PTS': 70,             # 45 min / 70 pts chosen by the user after testing (first version: 60 min / 90 pts)
       'BOX_BUFFER': 10,          # break = 5-min close more than 10 pts beyond the box high / low
       'BOX_OVERLAP': 0.5,        # 24 Dec 2026 (user): CASCADING = half or more of the new box lies inside one earlier box of the day; 0 = off
       'BOX_TO': '14:45',         # no box message after this time
       'PREV_HL_OVERRIDE': None}  # optional (high, low) to use instead of tradeguide's own previous-day data        # wall broken = 2 consecutive 5-min closes beyond the wall         # a failed covering within the last 45 min
BAD = re.compile(r'token|secret|authoriz|bearer|code=', re.I)


def hm(ts):
    return str(ts)[11:16]


def mins(t):
    h, m = map(int, t.split(':'))
    return h * 60 + m


def tstr(x):
    x = max(x, 0)
    return '%02d:%02d' % (x // 60, x % 60)


def ts_of(x):
    return x.get('timestamp') or x.get('recdate') or x.get('vixts') or ''


def load(name, day):
    for p in (os.path.join(OUT, name + '.json'), os.path.join(OUT, 'archive', day, name + '.json')):
        if not os.path.exists(p):
            continue
        try:
            d = json.load(open(p))
        except Exception:
            continue
        if isinstance(d, list):
            r = [x for x in d if isinstance(x, dict) and str(ts_of(x))[:10] == day]
            if r:
                return r
        elif isinstance(d, dict):
            r = {k: [x for x in v if isinstance(x, dict) and str(ts_of(x))[:10] == day] for k, v in d.items() if isinstance(v, list)}
            if any(r.values()):
                return r
    return {} if name == 'trend' else []


def parse_oi(day):
    snaps, spot, cur = [], {}, None
    p = os.path.join(BASE, 'tradelogger.log')
    if not os.path.exists(p):
        return snaps
    with open(p, 'r', errors='ignore') as f:
        for l in f:
            l = l.rstrip('\r\n')
            if l[:10] == day:
                t = l[11:16]
                m = re.search(r'IVIX: ([\d.]+), Nifty50: ([\d.]+), Nifty Futures: ([\d.]+)', l)
                if m:
                    spot[t] = float(m.group(2))
                if 'Filtered DataFrame with Relevant Data' in l:
                    cur = {'t': t, 'rows': {}}
                    continue
                if 'End of Few Strikes Dataframe' in l and cur is not None:
                    if cur['rows']:
                        snaps.append(cur)
                    cur = None
                continue
            if cur is not None:
                q = l.split()
                if len(q) == 8:
                    try:
                        cur['rows'][int(float(q[1]))] = (float(q[2]) / 1e5, float(q[3]) / 1e5)   # (call OI, put OI) in lakh
                    except ValueError:
                        pass
    for s in snaps:
        s['spot'] = spot.get(s['t'])
    return snaps


def at_or_before(rows, t, key):
    c = [r for r in rows if key(r) <= t]
    return c[-1] if c else None


def idx(snap, name):
    for i in (snap or {}).get('main_index', []):
        if i.get('index') == name:
            return i.get('ltp')
    return None


def walls(oi, spot):
    above = [k for k in oi['rows'] if k >= spot]
    below = [k for k in oi['rows'] if k <= spot]
    cw = sorted(above, key=lambda k: -oi['rows'][k][0])
    pw = sorted(below, key=lambda k: -oi['rows'][k][1])
    # nearest of the two biggest walls first (stop/target = closest strong wall, not a far one)
    cw = sorted(cw[:2], key=lambda k: k - spot) + cw[2:]
    pw = sorted(pw[:2], key=lambda k: spot - k) + pw[2:]
    return cw, pw


def prev_day_hl(day):
    """26 Oct 2026: previous trading session's Nifty high / low from tradeguide's own files.
    Returns (prev_day, high, low, last_time) or None. last_time < 15:25 means the data may be incomplete."""
    if CFG['PREV_HL_OVERRIDE']:
        h, l = CFG['PREV_HL_OVERRIDE']
        return ('override', h, l, '15:30')
    d0 = datetime.date.fromisoformat(day)
    for k in range(1, 8):
        pd = (d0 - datetime.timedelta(days=k)).isoformat()
        ov = [x for x in load('optvwap', pd) if not x.get('preopen') and hm(x['timestamp']) <= '15:31']
        if not ov:
            continue
        hs = [x['nifty'].get('day_high') for x in ov if x.get('nifty', {}).get('day_high')]
        ls = [x['nifty'].get('day_low') for x in ov if x.get('nifty', {}).get('day_low')]
        n5 = [e for e in load('nifty5min', pd) if e.get('ohlc', {}).get('high') and hm(e['timestamp']) <= '15:31']
        hs += [e['ohlc']['high'] for e in n5]
        ls += [e['ohlc']['low'] for e in n5]
        if hs and ls:
            return (pd, max(hs), min(ls), hm(ov[-1]['timestamp']))
    return None


def evaluate_day(day):
    """Return (alerts, context) for one day. Pure: reads files only."""
    OV = [x for x in load('optvwap', day) if not x.get('preopen')]
    MI = load('mainindex', day)
    TR = load('trend', day)
    SEC = load('sectors', day)
    OI = parse_oi(day)
    if not OV or not MI or not OI:
        return [], {'error': 'missing data (optvwap %d, mainindex %d, OI %d)' % (len(OV), len(MI), len(OI))}
    vs = TR.get('vix_set', []) if isinstance(TR, dict) else []
    mi0 = next((m for m in MI if hm(m['timestamp']) >= '09:16'), MI[0])
    bn0 = idx(mi0, 'BANK NIFTY')
    v0 = next((v for v in vs if hm(v['vixts']) >= '09:16'), vs[0] if vs else None)
    vix0 = v0['ivix'] if v0 else None
    gap_lbl = 'n/a'
    if SEC:
        s0 = SEC[0]['nifty']
        prev = s0['ltp'] / (1 + s0['chg_prev_pct'] / 100.0) if s0.get('chg_prev_pct') is not None else None
        n5 = [e for e in load('nifty5min', day) if e.get('ohlc', {}).get('open')]
        n0 = n5[0]['ohlc']['open'] if n5 else idx(mi0, 'NIFTY 50')
        if prev and n0:
            g = n0 - prev
            gap_lbl = ('SKIP (gap-up %+.0f)' % g) if g >= 50 else ('gap-down %+.0f (use run-start ref)' % g) if g <= -50 else 'ok (gap %+.0f)' % g
    alerts, last_type, active = [], {}, None
    cov_events, sw_state, spots = [], None, []   # sideways-from-failed-covering state
    open_side = {}   # side -> {'stop','target','state'}: no new same-side alert while one is open
    prev = None
    wall_warned = set()
    sz_run, sz_sent = 0, False           # 22 Oct 2026: seller-zone streak
    n5hl = {hm(e['timestamp']): e['ohlc'] for e in load('nifty5min', day) if e.get('ohlc', {}).get('high') and e['ohlc'].get('low')}
    boxes = []   # every box of the day: Box 1, Box 2, ... as [high, time, low, time]
    box, box_pts, box_dh, box_dl = None, [], None, None   # 24 Dec 2026: box = [high, time, low, time]; box_pts = (time, high, low) since the last break
    chop_side, chop_n, chop_done, chop_from, chop_last, side_now = '', 0, not CFG['CHOP_AT'], None, None, ''   # 23 Dec 2026: choppy-day check
    phl = prev_day_hl(day)               # 26 Oct 2026: previous session high / low
    lvl_state = {'H': {'armed': True, 'out': 0, 'broken': False}, 'L': {'armed': True, 'out': 0, 'broken': False}}
    pending_lvl = {'CE': None, 'PE': None}   # 26 Oct 2026: setup blocked only by yesterday's high / low
    hl_t = {'H': [None, None], 'L': [None, None]}   # 28 Oct 2026: [level, time it was made]
    tcau = {'CE': True, 'PE': True}       # 28 Oct 2026: CAUTION near today's high / low armed per side
    vix_told = False                     # 30 Dec 2026: 'waiting for VIX' message already sent for this PUT ok
    pending = {'CE': None, 'PE': None}   # 12 Oct 2026: side ok confirmed but VIX blocked -> wait for VIX >= 09:16
    for x in OV:
        t = hm(x['timestamp'])
        sg = x['signal']
        spot = x['nifty']['ltp']
        if not chop_done and t >= CFG['ENTRY_FROM']:   # side = 3+ strikes of one type above VWAP and none of the other; neutral runs are skipped
            chop_from = chop_from or t   # first run of the day
            c_n, p_n = x['scores'].get('ce_day') or 0, x['scores'].get('pe_day') or 0
            side_now = 'CE' if c_n >= 3 and p_n == 0 else 'PE' if p_n >= 3 and c_n == 0 else ''
            if side_now:
                if chop_side and side_now != chop_side:
                    chop_n, chop_last = chop_n + 1, t
                chop_side = side_now
        mi = at_or_before(MI, t, lambda r: hm(r['timestamp']))
        bn = idx(mi, 'BANK NIFTY')
        v = at_or_before(vs, t, lambda r: hm(r['vixts']))
        vix = v['ivix'] if v else None
        oi = at_or_before(OI, t, lambda r: r['t'])
        oi30 = at_or_before(OI, tstr(mins(t) - 30), lambda r: r['t']) or (OI[0] if OI else None)
        if not oi or spot is None:
            prev = x
            continue
        dput = sum(max(0, oi['rows'][k][1] - oi30['rows'][k][1]) for k in oi['rows'] if k <= spot + 50 and k in oi30['rows'])
        dcall = sum(max(0, oi['rows'][k][0] - oi30['rows'][k][0]) for k in oi['rows'] if k >= spot - 50 and k in oi30['rows'])
        cw, pw = walls(oi, spot)
        atm = next((r for r in x.get('strikes', []) if r['CE'].get('role') == 'ATM'), None)
        base = {'day': day, 't': t, 'spot': spot, 'bn': bn, 'bn0': bn0, 'vix': vix, 'vix0': vix0,
                'put_write30': round(dput, 1), 'call_write30': round(dcall, 1), 'rule_c_gap': gap_lbl,
                'call_walls': [(k, round(oi['rows'][k][0], 1)) for k in cw[:2]], 'put_walls': [(k, round(oi['rows'][k][1], 1)) for k in pw[:2]],
                'atm': atm['strike'] if atm else None, 'atm_ce': atm['CE']['ltp'] if atm else None, 'atm_pe': atm['PE']['ltp'] if atm else None}
        in_window = CFG['ENTRY_FROM'] <= t <= CFG['ENTRY_TO']
        lvl_block = {'CE': None, 'PE': None}   # 26 Oct 2026: CALL ok / PUT ok right at yesterday's high / low is misleading
        if phl:
            if abs(spot - phl[1]) <= CFG['PREV_NEAR'] and not lvl_state['H']['broken']:
                lvl_block['CE'] = 'prev high %.0f' % phl[1]
            if abs(spot - phl[2]) <= CFG['PREV_NEAR'] and not lvl_state['L']['broken']:
                lvl_block['PE'] = 'prev low %.0f' % phl[2]
        base['prev_hl'] = (phl[1], phl[2]) if phl else None
        # 28 Oct 2026 (user): no fresh CE within TODAY_NEAR pts of today's high, no fresh PE within TODAY_NEAR of today's low
        dh, dl = x['nifty'].get('day_high'), x['nifty'].get('day_low')
        today_block = {'CE': None, 'PE': None}
        if dh is not None and (hl_t['H'][0] is None or dh > hl_t['H'][0]):
            hl_t['H'] = [dh, t]
        if dl is not None and (hl_t['L'][0] is None or dl < hl_t['L'][0]):
            hl_t['L'] = [dl, t]
        old_h = hl_t['H'][1] is not None and mins(t) - mins(hl_t['H'][1]) >= CFG['TODAY_HL_AGE']
        old_l = hl_t['L'][1] is not None and mins(t) - mins(hl_t['L'][1]) >= CFG['TODAY_HL_AGE']
        if dh is not None and old_h and 0 <= dh - spot <= CFG['TODAY_NEAR']:
            today_block['CE'] = 'today high %.0f (made %s)' % (dh, hl_t['H'][1])
        if dl is not None and old_l and 0 <= spot - dl <= CFG['TODAY_NEAR']:
            today_block['PE'] = 'today low %.0f (made %s)' % (dl, hl_t['L'][1])
        base['today_hl'] = (dh, dl)
        for sd, o in open_side.items():   # update open alerts on this run's spot (5-min close logic)
            if o['state'] != 'open':
                continue
            if o['stop'] and ((sd == 'CE' and spot < o['stop']) or (sd == 'PE' and spot > o['stop'])):
                o['state'], o['t_stop'] = 'stopped', t
                last_type.pop(o['kind'], None)   # allow a fresh setup right after a stop
            elif o['target'] and ((sd == 'CE' and spot >= o['target']) or (sd == 'PE' and spot <= o['target'])):
                o['state'] = 'target'
            # 30 Oct 2026 (user): a target touched between runs counts. Use today's running high / low,
            # but only a NEW extreme made after the alert (hi0 / lo0 = day high / low when the alert fired).
            elif o['target'] and sd == 'CE' and dh is not None and o.get('hi0') is not None and dh > o['hi0'] and dh >= o['target']:
                o['state'] = 'target'
            elif o['target'] and sd == 'PE' and dl is not None and o.get('lo0') is not None and dl < o['lo0'] and dl <= o['target']:
                o['state'] = 'target'
        p_sg = prev['signal'] if prev else {'call_ok': False, 'put_ok': False, 'verdict': ''}

        def cooled(kind):
            return kind not in last_type or mins(t) - mins(last_type[kind]) >= CFG['COOLDOWN']

        def emit(kind, side, conds, stop, target, extra=''):
            ok = all(c[1] for c in conds)
            busy = kind.endswith('SETUP') or kind.startswith('REVERSAL')
            is_open = busy and open_side.get(side, {}).get('state') == 'open'
            a = dict(base, kind=kind, side=side, conds=conds, sent=ok and cooled(kind) and not is_open, stop=stop, target=target, extra=extra,
                     note='same-side alert still open' if (ok and is_open) else '')
            alerts.append(a)
            if a['sent']:
                last_type[kind] = t
                if busy:
                    open_side[side] = {'stop': stop, 'target': target, 'state': 'open', 'kind': kind, 'hi0': dh, 'lo0': dl, 't0': t, 'spot0': spot}
                    other = 'PE' if side == 'CE' else 'CE'
                    if open_side.get(other, {}).get('state') == 'open':
                        open_side[other]['state'] = 'flipped'
            return a

        # ---- 23 Dec 2026 (user): the signal behind a recent CE / PE SETUP has switched off -> tell the trader ----
        for sd, okkey, word in (('CE', 'call_ok', 'CALL ok'), ('PE', 'put_ok', 'PUT ok')):
            o = open_side.get(sd, {})
            if not o or not str(o.get('kind', '')).endswith('SETUP') or o.get('cancelled') or sg[okkey] or t <= o['t0']:
                continue
            if mins(t) - mins(o['t0']) > CFG['CANCEL_MIN'] or not (o['state'] == 'open' or (o['state'] == 'stopped' and o.get('t_stop') == t)):
                continue
            o['cancelled'] = True
            last_type.pop('%s SETUP CANCELLED' % sd, None)   # one message per setup, no cooldown between two setups
            emit('%s SETUP CANCELLED' % sd, 'WARN', [('%s off' % word, True)], None, None,
                 extra='%s switched off %d min after the %s %s SETUP. Nifty %.0f -> %.0f (%+.0f).%s The setup has lost its signal. If %s returns and the checks still pass, a new message follows.'
                 % (word, mins(t) - mins(o['t0']), o['t0'], sd, o['spot0'], spot, spot - o['spot0'],
                    ' Stop %s is also broken.' % o['stop'] if o['state'] == 'stopped' else '', word))
        # the cancelled setup is still open, so no fresh SETUP can be sent: say so when its signal returns (same BN / VIX / level checks)
        for sd, okkey, word in (('CE', 'call_ok', 'CALL ok'), ('PE', 'put_ok', 'PUT ok')):
            o = open_side.get(sd, {})
            if not (o.get('cancelled') and o.get('state') == 'open' and sg[okkey] and in_window) or lvl_block[sd] or today_block[sd] or bn is None or bn0 is None:
                continue
            tol = CFG['BN_TOL_PCT'] / 100
            if (sd == 'CE' and bn < bn0 * (1 - tol)) or (sd == 'PE' and (bn > bn0 * (1 + CFG['BN_TOL_PE'] / 100) or vix is None or vix0 is None or vix < vix0)):
                continue
            o['cancelled'] = False
            last_type.pop('%s SETUP BACK ON' % sd, None)
            emit('%s SETUP BACK ON' % sd, sd, [('%s on again' % word, True)], None, None,
                 extra='%s is on again after the %s %s SETUP was cancelled. Nifty %.0f -> %.0f (%+.0f). Stop: Nifty %s %s | Target: %s'
                 % (word, o['t0'], sd, o['spot0'], spot, spot - o['spot0'], '<' if sd == 'CE' else '>', o['stop'], o['target']))

        # CE / PE setups (on the run CALL ok / PUT ok first becomes true)
        if in_window and sg['call_ok'] and not p_sg['call_ok']:
            conds = [('BN not below 09:16 by >%.2f%%' % CFG['BN_TOL_PCT'], bn is not None and bn0 is not None and bn >= bn0 * (1 - CFG['BN_TOL_PCT'] / 100)),
                     ('VIX >= 09:16' if CFG['VIX_FILTER_CE'] else 'VIX not required for CE', (not CFG['VIX_FILTER_CE']) or (vix is not None and vix0 is not None and vix >= vix0)),
                     ('put writing >= %.0fL/30m' % CFG['MIN_WRITE'], dput >= CFG['MIN_WRITE']),
                     ('not within %d pts of %s' % (CFG['PREV_NEAR'], lvl_block['CE'] or 'prev high'), lvl_block['CE'] is None),
                     ('not within %d pts of %s' % (CFG['TODAY_NEAR'], today_block['CE'] or 'today high'), today_block['CE'] is None)]
            a = emit('CE SETUP', 'CE', conds, pw[0] if pw else None, cw[0] if cw else None)
            if a['sent']:
                active = a
            elif lvl_block['CE'] and all(ok for c, ok in conds[:3]) and not today_block['CE']:
                pending_lvl['CE'] = t   # only yesterday's high blocked it: send once the high is broken
            elif not conds[1][1]:
                pending['CE'] = t   # VIX blocked: alert later as soon as VIX >= 09:16 while CALL ok stays on
        if in_window and sg['put_ok'] and not p_sg['put_ok']:
            conds = [('BN not above 09:16 by >%.2f%%' % CFG['BN_TOL_PE'], bn is not None and bn0 is not None and bn <= bn0 * (1 + CFG['BN_TOL_PE'] / 100)),
                     ('VIX >= 09:16', (not CFG['VIX_FILTER_PE']) or (vix is not None and vix0 is not None and vix >= vix0)),
                     ('call writing >= %.0fL/30m' % CFG['MIN_WRITE'], dcall >= CFG['MIN_WRITE']),
                     ('not within %d pts of %s' % (CFG['PREV_NEAR'], lvl_block['PE'] or 'prev low'), lvl_block['PE'] is None),
                     ('not within %d pts of %s' % (CFG['TODAY_NEAR'], today_block['PE'] or 'today low'), today_block['PE'] is None)]
            a = emit('PE SETUP', 'PE', conds, cw[0] if cw else None, pw[0] if pw else None)
            if a['sent']:
                active = a
            elif lvl_block['PE'] and all(ok for c, ok in conds[:3]) and not today_block['PE']:
                pending_lvl['PE'] = t   # only yesterday's low blocked it: send once the low is broken
            elif not conds[1][1]:
                pending['PE'] = t   # VIX blocked: alert later as soon as VIX >= 09:16 while PUT ok stays on

        # 12 Oct 2026 (user rule): side ok already confirmed but VIX was below 09:16 -> alert as soon as VIX >= 09:16
        for sd, okkey in (('CE', 'call_ok'), ('PE', 'put_ok')):
            if not sg[okkey]:
                pending[sd] = None          # CALL ok / PUT ok switched off: nothing pending any more
            elif pending[sd] and pending[sd] != t and in_window and vix is not None and vix0 is not None and vix >= vix0 and not lvl_block[sd] and not today_block[sd]:
                wr = ('put writing %.0fL/30m' % dput) if sd == 'CE' else ('call writing %.0fL/30m' % dcall)
                conds = [('%s ok since %s' % ('CALL' if sd == 'CE' else 'PUT', pending[sd]), True), ('VIX now >= 09:16', True)]
                kind = '%s SETUP' % sd
                a = emit(kind, sd, conds, (pw[0] if pw else None) if sd == 'CE' else (cw[0] if cw else None),
                         (cw[0] if cw else None) if sd == 'CE' else (pw[0] if pw else None),
                         extra='late VIX confirm; %s' % wr)
                pending[sd] = None
                if a['sent']:
                    active = a
        # ---- 30 Dec 2026 (user): PUT ok is on and every other PE check passes, only VIX is missing -> inform once; it never blocks or changes another alert ----
        if not pending['PE']:
            vix_told = False
        elif CFG['VIX_WAIT_MSG'] and CFG['VIX_FILTER_PE'] and not vix_told and in_window and vix is not None and vix0 is not None and vix < vix0 \
                and bn is not None and bn0 is not None and bn <= bn0 * (1 + CFG['BN_TOL_PE'] / 100) and dcall >= CFG['MIN_WRITE'] \
                and not lvl_block['PE'] and not today_block['PE'] and open_side.get('PE', {}).get('state') != 'open':
            a = emit('PE WAITING FOR VIX', 'WARN', [('only VIX missing', True)], None, None,
                     extra='All other PE checks passed. VIX %.2f is below its 09:16 value %.2f.\nNot an entry yet: wait for the PE SETUP message. No message will follow if PUT ok goes off.' % (vix, vix0))
            a['shown'] = 'WAITING FOR VIX CONFIRM (PE)'
            vix_told = a['sent']
        # reversal confirmations (sent whenever they first appear; conditions shown for information)
        v_now, v_prev = sg.get('verdict', ''), p_sg.get('verdict', '')
        if in_window and v_now.startswith('REVERSAL') and 'confirmed' in v_now and not v_prev.startswith(v_now[:14]):
            up = 'UP' in v_now
            conds = [('BN %s 09:16' % ('above' if up else 'below'), bn is not None and bn0 is not None and ((bn > bn0) if up else (bn < bn0))),
                     ('VIX >= 09:16', vix is not None and vix0 is not None and vix >= vix0)]
            vgate = CFG['VIX_FILTER_CE'] if up else CFG['VIX_FILTER_PE']
            opp = 'PUT ok' if (up and sg.get('put_ok')) else 'CALL ok' if (not up and sg.get('call_ok')) else ''   # 23 Dec 2026 (user): say so when the opposite signal is still on
            a = emit('REVERSAL ' + ('UP' if up else 'DOWN'), 'CE' if up else 'PE', [('verdict confirmed', True), ('VIX >= 09:16', (not vgate) or conds[1][1])],
                     (pw[0] if pw else None) if up else (cw[0] if cw else None), (cw[0] if cw else None) if up else (pw[0] if pw else None),
                     extra='; '.join('%s %s' % (c, 'yes' if ok else 'NO') for c, ok in conds)
                     + ('\n\u26A0\uFE0F %s still on: not confirmed by premiums.' % opp if opp else '')
                     + ('\n' + CFG['SOUTH_NOTE'] if (not up and CFG['SOUTH_NOTE']) else ''))
            if a['sent']:
                active = a
        # near-wall warnings for the active alert
        # near-wall warning only while the alert is still open AND in profit (bug fix 9 Oct: fired on a stopped PE)
        if active and active['sent'] and not open_side.get(active['side'], {}).get('cancelled') and open_side.get(active['side'], {}).get('state') in ('open', 'target') \
                and ((active['side'] == 'CE' and spot > active['spot']) or (active['side'] == 'PE' and spot < active['spot'])):
            if active['side'] == 'CE' and cw:
                w = cw[0]
                grow = oi['rows'][w][0] - oi30['rows'].get(w, oi['rows'][w])[0]
                if 0 <= w - spot <= CFG['WALL_NEAR'] and grow > 0 and ('C', w) not in wall_warned:
                    wall_warned.add(('C', w))
                    emit('NEAR CALL WALL', 'CE', [('wall growing', True)], None, None, extra='%d calls %.0fL (+%.0fL/30m): book or trail' % (w, oi['rows'][w][0], grow))
            if active['side'] == 'PE' and pw:
                w = pw[0]
                grow = oi['rows'][w][1] - oi30['rows'].get(w, oi['rows'][w])[1]
                if 0 <= spot - w <= CFG['WALL_NEAR'] and grow > 0 and ('P', w) not in wall_warned:
                    wall_warned.add(('P', w))
                    emit('NEAR PUT WALL', 'PE', [('wall growing', True)], None, None, extra='%d puts %.0fL (+%.0fL/30m): book or trail' % (w, oi['rows'][w][1], grow))
        # ---- 22 Oct 2026: pullback / bounce warning while a CE / PE alert is open ----
        v_now2, v_prev2 = sg.get('verdict', ''), p_sg.get('verdict', '')
        for sd, lbl, kind in (('CE', 'Pullback - NOT confirmed', 'PULLBACK WARNING'), ('PE', 'Bounce - NOT confirmed', 'BOUNCE WARNING')):
            o = open_side.get(sd, {})
            if t <= CFG['WARN_TO'] and v_now2.startswith(lbl) and not v_prev2.startswith(lbl) and o.get('state') == 'open' and not o.get('cancelled'):
                emit(kind, 'WARN', [('%s alert open' % sd, True)], None, None,
                     extra='%s alert still open (stop Nifty %s %s). OptVWAP: %s (Direction Uncertain). Watch the stop; no new %s entry until the trend resumes.'
                     % (sd, '<' if sd == 'CE' else '>', o.get('stop'), lbl, sd))
        # ---- 26 Oct 2026: previous-day high / low nearby or broken ----
        if phl and '09:16' <= t <= CFG['WARN_TO']:
            pd_, ph, pl, plast = phl
            src = 'prev day %s H %.0f / L %.0f%s' % (pd_, ph, pl, '' if plast >= '15:25' else ' (data only until %s)' % plast)
            for key, lvl in (('H', ph), ('L', pl)):
                st = lvl_state[key]
                dist = (lvl - spot) if key == 'H' else (spot - lvl)   # positive = level not yet reached
                if abs(spot - lvl) > CFG['PREV_REARM']:
                    st['armed'] = True
                if st['armed'] and 0 <= dist <= CFG['PREV_NEAR']:
                    st['armed'] = False
                    emit('NEAR PREV %s' % ('HIGH' if key == 'H' else 'LOW'), 'LVL', [('within %d pts' % CFG['PREV_NEAR'], True)], None, None,
                         extra='%s %.0f is %.0f pts %s (%s). %s' % (
                             "Yesterday's high" if key == 'H' else "Yesterday's low", lvl, dist, 'above' if key == 'H' else 'below', src,
                             'Resistance: watch for rejection, or a 5-min close above it.' if key == 'H' else
                             'Support: watch for a bounce, or a 5-min close below it.'))
                beyond = (spot >= lvl + CFG['PREV_BREAK_PTS']) if key == 'H' else (spot <= lvl - CFG['PREV_BREAK_PTS'])
                st['out'] = st['out'] + 1 if beyond else 0
                if not st['broken'] and st['out'] >= CFG['PREV_BREAK_RUNS']:
                    st['broken'] = True
                    emit('PREV %s BROKEN' % ('HIGH' if key == 'H' else 'LOW'), 'LVL', [('5-min close %d+ pts beyond' % CFG['PREV_BREAK_PTS'], True)], None, None,
                         extra='Nifty %.0f: 5-min close %.0f pts %s yesterday\'s %s %.0f (%s). Check the CE/PE checklist before acting.' % (
                             spot, abs(spot - lvl), 'above' if key == 'H' else 'below', 'high' if key == 'H' else 'low', lvl, src))
        # 26 Oct 2026: setup that was blocked only by yesterday's high / low -> send once that level is broken
        for sd, okkey, key in (('CE', 'call_ok', 'H'), ('PE', 'put_ok', 'L')):
            if not sg[okkey]:
                pending_lvl[sd] = None
            elif pending_lvl[sd] and pending_lvl[sd] != t and in_window and lvl_state[key]['broken'] and not today_block[sd]:
                a = emit('%s SETUP' % sd, sd, [('%s ok since %s' % ('CALL' if sd == 'CE' else 'PUT', pending_lvl[sd]), True),
                                               ("yesterday's %s broken" % ('high' if sd == 'CE' else 'low'), True)],
                         (pw[0] if pw else None) if sd == 'CE' else (cw[0] if cw else None),
                         (cw[0] if cw else None) if sd == 'CE' else (pw[0] if pw else None),
                         extra="sent after yesterday's %s %.0f broke (5-min close %d+ pts beyond)" % ('high' if sd == 'CE' else 'low', phl[1] if sd == 'CE' else phl[2], CFG['PREV_BREAK_PTS']))
                pending_lvl[sd] = None
                if a['sent']:
                    active = a
        # ---- 28 Oct 2026 (user): CAUTION when an open CE nears today's high / open PE nears today's low ----
        for sd, lv, word in (('CE', dh, 'HIGH'), ('PE', dl, 'LOW')):
            if lv is None:
                continue
            dist = (lv - spot) if sd == 'CE' else (spot - lv)
            if dist > CFG['TODAY_REARM']:
                tcau[sd] = True
            o = open_side.get(sd, {})
            old = old_h if sd == 'CE' else old_l
            if o.get('state') == 'open' and not o.get('cancelled') and tcau[sd] and old and 0 <= dist <= CFG['TODAY_NEAR'] and t <= CFG['WARN_TO']:
                tcau[sd] = False
                emit('CAUTION! NEAR TODAY %s. QUIT %s' % (word, sd), 'WARN', [('%s alert open' % sd, True)], None, None,
                     extra="Nifty %.0f is %.0f pts from today's %s %.0f (made %s) while the %s alert is open (stop Nifty %s %s). Today's %s often turns price; a 5-min close %s it is needed for more."
                     % (spot, dist, word.lower(), lv, hl_t['H' if sd == 'CE' else 'L'][1], sd, '<' if sd == 'CE' else '>', o.get('stop'), word.lower(), 'above' if sd == 'CE' else 'below'))
        # ---- 22 Oct 2026: seller zone (both premiums below VWAP) ----
        if v_now2.startswith('Both sides below VWAP'):
            sz_run += 1
        else:
            sz_run, sz_sent = 0, False
        if sz_run >= CFG['SZ_RUNS'] and not sz_sent and CFG['ENTRY_FROM'] <= t <= CFG['SW_END']:
            sz_sent = True
            rng = 'put wall %s - call wall %s' % (pw[0] if pw else 'n/a', cw[0] if cw else 'n/a')
            emit('SELLER ZONE', 'SZ', [('both sides below VWAP %d runs' % CFG['SZ_RUNS'], True)], None, None,
                 extra='\n'.join(['\u2022 CE and PE premiums are both below their VWAP: time decay is working against option buyers on both sides.',
                                   '\u2022 For a buyer: no fresh CE/PE entry here; wait for CALL ok or PUT ok to come back.',
                                   '\u2022 Range now %s: wait for a 5-min close beyond one side with OptVWAP confirming.' % rng]))
        # ---- 23 Dec 2026 (user): choppy-day warning, once a day; it never blocks or changes another alert ----
        # late start (first run after 09:31): wait until 55 min of runs are in, as on a normal day (09:21-10:16)
        chop_due = CFG['CHOP_AT'] if not chop_from or chop_from <= '09:31' else max(CFG['CHOP_AT'], tstr(mins(chop_from) + 55))
        if not chop_done and t >= chop_due:
            chop_done = True
            if chop_n >= CFG['CHOP_SWAPS'] and t <= CFG['CHOP_LATEST']:
                steady = side_now == chop_side and mins(t) - mins(chop_last) >= CFG['CHOP_STEADY']
                a = emit('CHOPPY DAY', 'WARN', [('%d+ side swaps by %s' % (CFG['CHOP_SWAPS'], t), True)], None, None,
                         extra='Signal swapped CE \u2194 PE %d times since %s%s.\nTrade only on a CE / PE SETUP alert.' % (chop_n, chop_from, ', last at %s' % chop_last if steady else ''))
                if steady:
                    a['shown'] = 'CHOPPY START, NOW STEADY ON %s SIDE' % side_now
        # ---- 24 Dec 2026 (user): Nifty stuck in a box -> one message per box; it never blocks another alert ----
        if CFG['BOX_MIN'] and t >= '09:16':
            c5 = n5hl.get(t, {})
            b_hi, b_lo = max(spot, c5.get('high', spot)), min(spot, c5.get('low', spot))
            if box_dh is not None and dh is not None and dh > box_dh:   # a new day high / low since the last run belongs to this run
                b_hi = max(b_hi, dh)
            if box_dl is not None and dl is not None and dl < box_dl:
                b_lo = min(b_lo, dl)
            box_dh, box_dl = dh, dl
            if box and (spot > box[0] + CFG['BOX_BUFFER'] or spot < box[2] - CFG['BOX_BUFFER']):
                up = spot > box[0]
                if t <= CFG['BOX_TO']:
                    kind = 'BOX BROKEN %s' % ('UP' if up else 'DOWN')
                    inside = ['Box %d (%.0f-%.0f)' % (n + 1, q[2], q[0]) for n, q in enumerate(boxes[:-1]) if q[2] <= spot <= q[0]]
                    last_type.pop(kind, None)
                    a = emit(kind, 'CE' if up else 'PE', [('5-min close beyond the box', True)], None, None,
                         extra='5-min close %.0f pts %s the box %s %.0f (box %.0f-%.0f).%s\nNot an entry by itself: look for %s ok and a %s SETUP. In testing, 1 in 3 breaks went back into the box within 30 min.'
                         % (abs(spot - (box[0] if up else box[2])), 'above' if up else 'below', 'high' if up else 'low', box[0] if up else box[2], box[2], box[0],
                            '\nBUT Nifty is still inside %s.' % ' and '.join(inside) if inside else '',
                            'CALL' if up else 'PUT', 'CE' if up else 'PE'))
                    a['shown'] = 'BOX %d BROKEN %s' % (len(boxes), 'UP' if up else 'DOWN')
                box, box_pts = None, []          # broken: a new box needs a fresh BOX_MIN minutes
            box_pts.append((t, b_hi, b_lo))
            if not box:
                w = [q for q in box_pts if mins(t) - mins(q[0]) <= CFG['BOX_MIN'] + 1]
                if mins(t) - mins(w[0][0]) >= CFG['BOX_MIN'] - 3 and len(w) >= CFG['BOX_MIN'] / 5 - 2:
                    top, bot = max(w, key=lambda q: q[1]), min(w, key=lambda q: q[2])
                    if top[1] - bot[2] <= CFG['BOX_PTS']:
                        box = [top[1], top[0], bot[2], bot[0]]
                        over = [n + 1 for n, q in enumerate(boxes) if min(box[0], q[0]) - max(box[2], q[2]) >= CFG['BOX_OVERLAP'] * (box[0] - box[2])] if CFG['BOX_OVERLAP'] else []
                        boxes.append(box)
                        if t <= CFG['BOX_TO']:
                            last_type.pop('NIFTY BOX', None)   # one message per box, no cooldown between two boxes
                            a = emit('NIFTY BOX', 'WARN', [('within %d pts for %d min' % (CFG['BOX_PTS'], CFG['BOX_MIN']), True)], None, None,
                                 extra='Upper break point: %.0f (High %.0f at %s, +%d buffer)\nLower break point: %.0f (Low %.0f at %s, -%d buffer)\nBreak = 5-min close beyond one of these.'
                                 % (box[0] + CFG['BOX_BUFFER'], box[0], box[1], CFG['BOX_BUFFER'], box[2] - CFG['BOX_BUFFER'], box[2], box[3], CFG['BOX_BUFFER']))
                            a['shown'] = 'WARNING: NIFTY STUCK IN BOX %d. NO FRESH TRADE' % len(boxes)
                            if over:
                                last_type.pop('CASCADING BOXES', None)
                                a = emit('CASCADING BOXES', 'WARN', [('new box overlaps an earlier box', True)], None, None,
                                         extra='Box %d (%.0f-%.0f) lies mostly inside %s.' % (len(boxes), box[2], box[0],
                                               ' and '.join('Box %d (%.0f-%.0f)' % (n, boxes[n - 1][2], boxes[n - 1][0]) for n in over)))
                                a['shown'] = 'DANGER: CASCADING BOXES FOUND. CHK MANUAL'
        # ---- sideways from failed covering ----
        spots.append((t, spot))
        oi5 = at_or_before(OI, tstr(mins(t) - 5), lambda r: r['t'])
        oi15 = at_or_before(OI, tstr(mins(t) - 15), lambda r: r['t'])
        near = [k for k in oi['rows'] if spot - 100 <= k <= spot + 100]
        for side, ix in (('C', 0), ('P', 1)):
            for ref in (oi5, oi15):
                if not ref or ref is oi:
                    continue
                ks = [k for k in near if k in ref['rows']]
                if not ks:
                    continue
                nowv = sum(oi['rows'][k][ix] for k in ks); bef = sum(ref['rows'][k][ix] for k in ks)
                if bef > 0 and (nowv - bef) / bef * 100 <= -CFG['COV_PCT']:
                    if not any(e['side'] == side and mins(t) - mins(e['t']) < 15 for e in cov_events):
                        cov_events.append({'side': side, 't': t, 'ks': ks, 'before': bef, 'pct': round((nowv - bef) / bef * 100, 1), 'failed': None})
                    break
        for e in cov_events:   # covering fails when the covered OI comes back within 30 min
            if e['failed'] is None and 0 < mins(t) - mins(e['t']) <= 30:
                ix = 0 if e['side'] == 'C' else 1
                cur = sum(oi['rows'][k][ix] for k in e['ks'] if k in oi['rows'])
                if cur >= CFG['COV_BACK'] * e['before']:
                    e['failed'] = t
        if sw_state is None and '09:30' <= t <= CFG['SW_END'] and oi15:
            recent = [e for e in cov_events if e['failed'] and mins(t) - mins(e['failed']) <= CFG['SW_LOOKBACK']]
            cg = sum(oi['rows'][k][0] - oi15['rows'][k][0] for k in oi['rows'] if spot < k <= spot + 150 and k in oi15['rows'])
            pg = sum(oi['rows'][k][1] - oi15['rows'][k][1] for k in oi['rows'] if spot - 150 <= k < spot and k in oi15['rows'])
            last30 = [v for tt, v in spots if mins(t) - mins(tt) <= 30]
            rng = max(last30) - min(last30) if len(last30) >= 4 else 999
            if recent and cg >= CFG['SW_GROW'] and pg >= CFG['SW_GROW'] and rng <= CFG['SW_RANGE'] and cw and pw and cw[0] - pw[0] <= CFG['SW_MAX_WIDTH']:
                e = recent[-1]
                a = emit('sideways-alert-covering', 'SW', [('failed covering', True), ('both walls growing', True), ('30m range <= %d' % CFG['SW_RANGE'], True)],
                         None, None, extra='%s covering %s%% at %s failed by %s; calls +%.0fL above, puts +%.0fL below in 15m; 30m range %.0f pts. Range %d-%d: option buyers stay out (time decay).'
                         % ('Call' if e['side'] == 'C' else 'Put', e['pct'], e['t'], e['failed'], cg, pg, rng, pw[0], cw[0]))
                if a['sent']:
                    sw_state = {'ceiling': cw[0], 'floor': pw[0], 'since': t, 'out': 0, 'dir': None}
        elif sw_state is not None:
            d = 'up' if spot > sw_state['ceiling'] else 'down' if spot < sw_state['floor'] else None
            sw_state['out'] = sw_state['out'] + 1 if (d and d == sw_state['dir']) else (1 if d else 0)
            sw_state['dir'] = d
            if d and sw_state['out'] >= CFG['SW_BREAK_RUNS']:
                up = d == 'up'
                emit('sideways-covering-wall-broken', 'CE' if up else 'PE', [('5-min close beyond wall', True)], None, None,
                     extra='Sideways since %s ended: Nifty %.0f closed %s the %s wall %d. Check CE/PE checklist before acting.'
                     % (sw_state['since'], spot, 'ABOVE' if up else 'BELOW', 'call' if up else 'put', sw_state['ceiling'] if up else sw_state['floor']))
                sw_state = None
        prev = x
    return alerts, {'gap': gap_lbl, 'bn0': bn0, 'vix0': vix0, 'runs': len(OV)}


def message(a):
    em = {'CE': '\U0001F7E2', 'PE': '\U0001F534', 'SW': '\u26AA', 'WARN': '\U0001F7E1', 'SZ': '\u26AB', 'LVL': '\U0001F535'}.get(a['side'], '')
    if a['kind'].startswith('REVERSAL'):
        em += '\u21A9'   # 22 Oct 2026: return arrow marks a confirmed reversal
    shown = {'REVERSAL UP': 'REVERSED! NOW TO NORTH', 'REVERSAL DOWN': 'REVERSED! NOW TO SOUTH',
             'CHOPPY DAY': 'CHOPPY DAY! BE CAREFUL WITH FRESH CE / PE',
             'NIFTY BOX': 'WARNING: NIFTY STUCK IN BOX. NO FRESH TRADE'}.get(a['kind'], a['kind'])   # 26 Oct 2026: user's wording
    shown = a.get('shown') or shown
    lines = ['%s %s %s | Nifty %.0f' % (em, shown, a['t'], a['spot'])]
    if a['kind'].endswith('SETUP') or a['kind'].startswith('REVERSAL'):
        lines.append('BN %s (09:16 %s) | VIX %s (09:16 %s) | put wr %.0fL, call wr %.0fL /30m' % (
            a['bn'], a['bn0'], a['vix'], a['vix0'], a['put_write30'], a['call_write30']))
        if a['atm']:
            lines.append('ATM %s CE %.1f / PE %.1f' % (a['atm'], a['atm_ce'] or 0, a['atm_pe'] or 0))
        lines.append('Stop: Nifty %s %s | Target: %s' % ('<' if a['side'] == 'CE' else '>', a['stop'], a['target']))
        lines.append('Walls C %s | P %s' % (a['call_walls'], a['put_walls']))
        if a.get('prev_hl'):
            lines.append('Prev day H %.0f / L %.0f' % a['prev_hl'])
        lines.append('Rule C: %s' % a['rule_c_gap'])
    if a.get('extra'):
        lines.append(a['extra'])
    lines.append('Info only, not advice.')
    return '\n'.join(lines)


def outcome(a, day):
    """Replay only: what Nifty did after the alert, from nifty5min candles."""
    n5 = [e for e in load('nifty5min', day) if e.get('ohlc', {}).get('high')]
    after = [e for e in n5 if hm(e['timestamp']) > a['t'] and hm(e['timestamp']) <= '15:15']
    if not after:
        return {}
    s = 1 if a['side'] == 'CE' else -1
    hi = [e['ohlc']['high'] for e in after]
    lo = [e['ohlc']['low'] for e in after]
    mfe = (max(hi) - a['spot']) if s == 1 else (a['spot'] - min(lo))
    mae = (a['spot'] - min(lo)) if s == 1 else (max(hi) - a['spot'])
    first = None
    for e in after:
        if a.get('stop') and ((s == 1 and e['last_price'] < a['stop']) or (s == -1 and e['last_price'] > a['stop'])):   # stop on 5-min close
            first = 'STOP %s' % hm(e['timestamp']); break
        if a.get('target') and ((s == 1 and e['ohlc']['high'] >= a['target']) or (s == -1 and e['ohlc']['low'] <= a['target'])):
            first = 'TARGET %s' % hm(e['timestamp']); break
    t60 = [e for e in after if mins(hm(e['timestamp'])) <= mins(a['t']) + 60]
    r60 = (t60[-1]['last_price'] - a['spot']) * s if t60 else None
    return {'mfe': round(mfe), 'mae': round(mae), 'first': first or 'neither', 'pts_60m': round(r60) if r60 is not None else None,
            'pts_close': round((after[-1]['last_price'] - a['spot']) * s)}


def replay(days):
    for d in days:
        al, ctx = evaluate_day(d)
        print('==== %s  %s' % (d, ctx))
        for a in al:
            tag = 'SENT    ' if a['sent'] else 'filtered'
            why = '' if a['sent'] else ' (failed: %s)' % ', '.join(c for c, ok in a['conds'] if not ok) if any(not ok for c, ok in a['conds']) else ' (%s)' % (a.get('note') or 'cooldown')
            o = outcome(a, d) if a['kind'].endswith('SETUP') or a['kind'].startswith('REVERSAL') else {}
            if a['kind'] == 'sideways-alert-covering':
                n5 = [e for e in load('nifty5min', d) if e.get('ohlc', {}).get('high') and a['t'] < hm(e['timestamp']) and mins(hm(e['timestamp'])) <= mins(a['t']) + 60]
                if n5:
                    o = {'next60_range': round(max(e['ohlc']['high'] for e in n5) - min(e['ohlc']['low'] for e in n5)), 'next60_net': round(n5[-1]['last_price'] - a['spot'])}
            print('%s %s %-15s Nifty %.0f stop %s tgt %s | putwr %.0f callwr %.0f | %s%s %s' % (
                tag, a['t'], a['kind'], a['spot'], a['stop'], a['target'], a['put_write30'], a['call_write30'],
                a.get('extra', ''), why, o))


def live(dry):
    day = datetime.datetime.now().strftime('%Y-%m-%d')
    al, ctx = evaluate_day(day)
    sp = os.path.join(OUT, 'tg_alerts_state.json')
    try:
        st = json.load(open(sp))
    except Exception:
        st = {}
    sent = set(st.get(day, []))
    now = datetime.datetime.now().strftime('%H:%M')
    fresh = [a for a in al if a['sent'] and '%s %s' % (a['t'], a['kind']) not in sent]
    for a in fresh:   # never send stale alerts (e.g. after a mid-day restart): older than 10 min are only marked
        if mins(now) - mins(a['t']) > 10:
            sent.add('%s %s' % (a['t'], a['kind']))
    new = [a for a in fresh if '%s %s' % (a['t'], a['kind']) not in sent]
    for a in new:
        txt = message(a)
        if dry:
            print(txt + '\n')
        else:
            try:
                sys.path.insert(0, BASE)
                import asgboom
                asgboom.send(txt)
            except Exception as e:
                print('send failed: %s' % str(e)[:120])
                continue
        sent.add('%s %s' % (a['t'], a['kind']))
    if not dry:
        st = {k: v for k, v in st.items() if k >= (datetime.date.today() - datetime.timedelta(days=7)).isoformat()}
        st[day] = sorted(sent)
        json.dump(st, open(sp, 'w'), indent=1)
    return len(new)


if __name__ == '__main__':
    a = sys.argv[1:]
    if '--replay' in a:
        replay([x for x in a if re.match(r'\d{4}-\d{2}-\d{2}$', x)])
    elif '--live' in a:
        n = live('--dry-run' in a)
        print('new alerts: %d' % n)
    else:
        print(__doc__)
