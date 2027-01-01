UP = 25160      # alarm when Nifty goes ABOVE this
DOWN = 25020    # alarm when Nifty goes BELOW this

"""Sound alarm when Nifty goes above / below your levels.
Reads tradeguide's own json_output/mainindex.json (new value every 5 minutes). Read-only: it changes nothing and sends nothing.
Change UP and DOWN above, save, then double-click nifty_alarm.bat. Stop: close the window or Ctrl+C"""
import json, os, time, datetime
try:
    import winsound
except ImportError:
    winsound = None
FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'json_output', 'mainindex.json')
up, dn = float(UP), float(DOWN)


def latest():
    try:
        with open(FILE) as f:
            x = json.load(f)[-1]
        return x['timestamp'], next(float(i['ltp']) for i in x['main_index'] if i['index'] == 'NIFTY 50')
    except Exception:
        return None, None          # file is being written: try again on the next check


def alarm(high):
    for _ in range(12):
        if winsound:
            winsound.Beep(1800 if high else 700, 450)
        else:
            print('\a', end='', flush=True)
        time.sleep(0.15)


def check(state, last):
    ts, v = latest()
    if not ts or ts == last or not ts.startswith(datetime.date.today().isoformat()):
        return state, last
    new = 'UP' if v > up else 'DOWN' if v < dn else ''
    print('%s  Nifty %.0f  %s' % (ts[11:16], v, '*** ABOVE %.0f ***' % up if new == 'UP' else '*** BELOW %.0f ***' % dn if new == 'DOWN' else 'inside'), flush=True)
    if new and new != state:
        alarm(new == 'UP')
    return new, ts


if __name__ == '__main__':
    print('Nifty alarm: above %.0f = high beep, below %.0f = low beep. Test beep now. Ctrl+C to stop.' % (up, dn), flush=True)
    if winsound:
        winsound.Beep(1200, 400)
    st, la = '', None
    try:
        while True:
            st, la = check(st, la)
            time.sleep(3)
    except KeyboardInterrupt:
        print('stopped')
