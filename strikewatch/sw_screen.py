"""strikewatch: the live table in the command window. Rounding happens here and only here."""
import os
import sys

from sw_engine import round_half_up

RESET, GREY, RED, GREEN, YELLOW, BOLD = (f"\x1b[{c}m" for c in ("0", "90", "91", "92", "93", "1"))
STATUS_COLOUR = {"OK": GREEN, "SLOW": YELLOW, "STARTING": YELLOW, "UNSTABLE": YELLOW,
                 "DOWN": RED, "NO TICKS": RED, "CLOSED": GREY}


def setup_console():
    """Windows: allow colours, and turn QuickEdit off so a mouse click cannot freeze the screen."""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except AttributeError:
        pass
    if os.name != "nt":
        return
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.GetStdHandle.restype = wintypes.HANDLE
    mode = wintypes.DWORD()
    out = wintypes.HANDLE(k.GetStdHandle(-11))
    if k.GetConsoleMode(out, ctypes.byref(mode)):
        k.SetConsoleMode(out, mode.value | 0x0004)              # colours
    inp = wintypes.HANDLE(k.GetStdHandle(-10))
    if k.GetConsoleMode(inp, ctypes.byref(mode)):
        k.SetConsoleMode(inp, (mode.value & ~0x0040) | 0x0080)  # QuickEdit off


def grouped(x):
    return f"{x:,}"


def price(inst):
    return "-" if inst is None or inst.ltp is None else grouped(round_half_up(inst.ltp))


def signed(x):
    if x is None:
        return "-"
    n = round_half_up(x)
    return f"{n:+d}" if n else "0"


def lakhs(x):
    if x is None:
        return "-"
    v = round(x / 100000, 1)
    return f"{v:+.1f}L" if v else "0"


def side(strike, inst, now, stale):
    change = inst.change_1m(now) if inst else None
    n = round_half_up(change) if change is not None else 0
    arrow, colour = ("▲", GREEN) if n > 0 else ("▼", RED) if n < 0 else (" ", "")
    oi = lakhs(inst.oi_change_3m(now) if inst else None)
    end = RESET if colour else ""
    if stale:
        return GREY + " | ".join((f"{grouped(strike):>7}", f"{price(inst):>7}{arrow}",
                                  f"{signed(change):>5}", f"{oi:>9}")) + RESET
    return " | ".join((f"{grouped(strike):>7}", f"{BOLD}{price(inst):>7}{RESET}{colour}{arrow}{end}",
                       f"{colour}{signed(change):>5}{end}", f"{oi:>9}"))


TITLES = " | ".join((f"{'Strike':>7}", f"{'LTP':>7} ", f"{'1m':>5}", f"{'OI 3m Chg':>9}"))


def build(engine, status, age, wall, now, test=False, notes=(), infer=("", False)):
    stale = status in ("DOWN", "NO TICKS")
    tick = "" if age is None else f"   tick {age:.1f}s ago"
    if age is not None and status == "DOWN":
        tick = f"{RED}{tick}{RESET}"
    shown = "DOWN - NO DATA" if status == "DOWN" else status
    atm = "-" if engine.atm is None else grouped(engine.atm)
    title = f"{YELLOW}TEST - NOT REAL PRICES{RESET}  " if test else ""
    lines = [
        f"{title}{BOLD}STRIKEWATCH{RESET}  {wall:%H:%M:%S}   Expiry {engine.expiry:%d-%b (%a)}   "
        f"Nifty {BOLD}{price(engine.index)}{RESET}   ATM {atm}",
        f"Feed: {STATUS_COLOUR[status]}{shown}{RESET}{tick}", "",
        f"{'':6}| {'CE':^{len(TITLES)}} || {'PE':^{len(TITLES)}} |",
        f"{'':6}| {TITLES} || {TITLES} |",
        "-" * (14 + 2 * len(TITLES))]
    for label, cs, ce, ps, pe in engine.rows():
        lines.append(f"{label:<6}| {side(cs, ce, now, stale)} || {side(ps, pe, now, stale)} |")
    if engine.rows():
        text, active = infer
        colour = BOLD + RED if active else YELLOW
        width = 2 * len(TITLES) + 4
        lines.append("-" * (14 + 2 * len(TITLES)))
        lines.append(f"{'Infer':<6}| " + (f"{colour}{text:<{width}}{RESET}" if text else f"{'-':<{width}}") + " |")
    if engine.atm is None:
        lines.append("  waiting for the first Nifty price...")
    lines += ["", f"{GREY}1m = change in the last minute.  OI 3m Chg = OI change in 3 minutes, in lakhs.  Ctrl+C stops.{RESET}"]
    lines += [f"{YELLOW}{n}{RESET}" for n in notes]
    return lines


class Screen:
    def __init__(self):
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")        # separate screen, cursor hidden

    def draw(self, lines):
        sys.stdout.write("\x1b[H" + "".join(l + "\x1b[K\n" for l in lines) + "\x1b[J")
        sys.stdout.flush()

    def close(self):
        sys.stdout.write("\x1b[?25h\x1b[?1049l")
        sys.stdout.flush()
