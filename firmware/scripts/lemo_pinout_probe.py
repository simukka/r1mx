#!/usr/bin/env python3
"""
lemo_pinout_probe.py -- identify the RED ONE MX rear LEMO connector and map its
pinout, using a Bus Pirate 5/6 as an automated continuity matrix.

STATUS: THE HEADLINE QUESTION IS ANSWERED -- IT IS RS-232, NOT ETHERNET
-----------------------------------------------------------------------
2026-08-16, by direct copper tracing of the bench unit (LEMO -> internal cable
P/N 140-000019 -> J5 -> U3), U3 being a MAX3221 RS-232 line driver/receiver
(`components/cpu_io_board/datasheets/max3221.pdf`, TI SLLS348P pin numbering):

    LEMO  1 -> U3 pin 8  RIN         RS-232 receiver input   = camera RX
    LEMO  7 -> U3 pin 13 DOUT        RS-232 driver output    = camera TX
    LEMO  8 -> U3 pin 14 GND  + 12 FORCEON                   = signal ground
    LEMO  2, 4, 6         wired, destination not yet traced
    LEMO  3, 5, 9, 10     not connected

Six wired conductors, which independently confirms the only verified=1 hardware
record in `r1mx.db` (`components` id 200, J5: "Internal cable P/N 140-000019
interconnects this header to LEMO ENG 1B (10 pin). Only 6 pins are connected.").

A MAX3221 has exactly two RS-232-level pins, RIN and DOUT, and both are now
accounted for. So this connector CANNOT carry a differential pair, and the
9-pin/4-pair RJ45 table that used to sit in `debug_interfaces.md` describes
something that is not on this connector. Physical Ethernet -- and with it the
unauthenticated WDB agent on UDP 17185 -- is not reachable here.

WHAT IS LEFT FOR THIS SCRIPT
----------------------------
Two jobs, both still worth doing:

  1. Map LEMO 2, 4 and 6. They cannot be a second RS-232 channel: U3 is the only
     MAX3221 on the board and both of its bus pins are taken. Live candidates are
     an accessory power rail, a cable-detect / ID line into the CPLD (U17,
     XC2C256), or a logic-level second port. The camera-OFF continuity matrix
     buckets them (bonded to pin 8 = ground, bonded to each other = a pair, open
     = a driven signal) without risking anything.
  2. Independently confirm the trace on `cam-working-01` before a cable is built
     against it, since a mis-traced ground is how you feed RS-232 into a rail.

WHY THIS WORKS
--------------
A 10/100 Ethernet port is transformer-coupled. The two pins of a differential
pair are DC-connected *to each other* through a magnetics winding (~1-2 ohm) and
DC-isolated from everything else. An RS-232 or RS-422 transceiver presents high
impedance on every pin, with no low-resistance pin-to-pin path anywhere.

So the presence or absence of low-resistance pin pairs, measured with the camera
switched OFF, identifies the connector type. The trace above has already made
that call for J5 -- expect ZERO bonded pairs here -- but the same matrix is what
sorts the three untraced pins: bonded to LEMO 8 means ground, bonded to each
other means a pair, open means a driven signal or an unpopulated wire. It costs
nothing and is completely safe.

The Bus Pirate has no ohmmeter, so resistance is derived from its 10k pull-ups:
with pull-ups on and pin Y driven low, a pin X connected to Y through R reads

    V = Vpu * R / (R + Rpu)   =>   R = Rpu * V / (Vpu - V)

Vpu is self-calibrated from the pins that read open rather than assumed to be
3.3V. When k pins share a node their pull-ups parallel, so Rpu_eff = 10k/k; the
script derives k from the digital matrix and corrects, flagging any cell where
it did.

SAFETY
------
* NEVER DRIVE A PIN HIGH. This script emits only `a` (drive low) and `@` (input),
  never `A`. Every measurement sinks current; nothing is ever sourced into the
  camera, so an unpowered board cannot be back-fed through its ESD diodes. This
  is the core invariant and `test_hw_safety.py` asserts it.
* The camera-OFF `matrix` pass needs no flag. It is the safe default and it is
  where the answer comes from.
* NEVER PUT THE BUS PIRATE ON LEMO 7 WITH THE CAMERA POWERED. This is no longer
  a hypothetical: LEMO 7 is a traced MAX3221 DOUT, so it idles at -5..-12V, and
  Bus Pirate IO tolerates 1.2-5V. `live` refuses outright to include it -- see
  HOSTILE_PINS. Leave that wire off the breakout; a DMM handles it.
* `live` touches a POWERED connector and therefore requires --allow-powered AND
  a DMM gate. The gate makes the operator measure every pin against chassis and
  type the readings in; any value outside -0.5..+5.0V aborts. Pull-ups are forced
  OFF in `live` so we never inject 3.3V into a driven line.
* Never probe during recording. See memory: recording-halt-disrupts-realtime.

Prerequisites:
  pip install pyserial
  sudo usermod -aG dialout $USER  (then re-login or: newgrp dialout)

USAGE
-----
  # 0. prove the instrument -- NOTHING connected to the Bus Pirate
  python3 firmware/scripts/lemo_pinout_probe.py selftest

  # 1. prove the METHOD on a known-good RJ45 jack with magnetics (dead NIC,
  #    spare Ethernet breakout). Must report 4 bonded pairs, or nothing
  #    measured on the camera can be trusted.
  python3 firmware/scripts/lemo_pinout_probe.py matrix --pins 8 --id control-rj45

  # 2. the real measurement -- CAMERA OFF, 10-pin LEMO. Sorts pins 2/4/6 and
  #    re-confirms the trace (expect 0 bonded pairs, pin 8 = ground).
  python3 firmware/scripts/lemo_pinout_probe.py matrix --pins 10 --id bench-broken

  # 3. camera ON, after the DMM gate. LEMO 7 is refused (RS-232 driver output).
  python3 firmware/scripts/lemo_pinout_probe.py live --pins 10 --id bench-broken \\
      --allow-powered

  # parser checks, no hardware needed
  python3 firmware/scripts/lemo_pinout_probe.py parsers
"""

from __future__ import annotations

import argparse
import datetime
import glob
import itertools
import json
import os
import re
import sys
import time
from pathlib import Path

_HERE = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# Measurement constants
# ---------------------------------------------------------------------------
PULLUP_OHMS = 10_000.0          # Bus Pirate 5/6: "10Kohms @ 3.3V"
BONDED_MAX_OHMS = 10.0          # magnetics winding: ~1-2 ohm
COUPLED_MAX_OHMS = 1_000.0      # Bob Smith centre-tap pair: 75+75 = ~150 ohm
GROUNDED_MAX_VOLTS = 0.20       # idle-sweep threshold for "tied to the ground lead"
SAFE_VMIN, SAFE_VMAX = -0.5, 5.0        # Bus Pirate IO tolerance, with margin
FREQ_CHANNELS = (1, 3, 5, 7)    # only odd RP2xxx channels have a frequency counter
FLP_HZ = 62.5                   # 10/100 auto-neg fast-link-pulse burst rate (16 ms)

BONDED, COUPLED, OPEN = "BONDED", "COUPLED", "OPEN"

# The unsourced table that used to live in debug_interfaces.md, kept here so
# `report` can show a measurement refuting it. LEMO pin -> RJ45 pin. SUPERSEDED
# by TRACED_PINOUT below; retained only so a future session recognises it.
DOCUMENTED_TABLE = {1: 3, 2: 6, 3: 1, 4: 2, 5: 7, 6: 8, 7: 4, 8: 5}
DOCUMENTED_PAIRS = [(1, 2), (3, 4), (5, 6), (7, 8)]

# Ground truth, 2026-08-16: copper traced from the LEMO through internal cable
# P/N 140-000019 and header J5 to U3 = MAX3221 (TI SLLS348P pin numbering, NOT
# Maxim's -- they differ, and reading the wrong one turns RIN into a charge-pump
# capacitor terminal). LEMO pin -> (U3 pin(s), U3 signal, meaning).
TRACED_PINOUT = {
    1:  ((8,),     "RIN",           "camera RX  (host TX -> camera)"),
    2:  (None,     None,            "wired, destination not yet traced"),
    3:  ((),       None,            "not connected"),
    4:  (None,     None,            "wired, destination not yet traced"),
    5:  ((),       None,            "not connected"),
    6:  (None,     None,            "wired, destination not yet traced"),
    7:  ((13,),    "DOUT",          "camera TX  (camera -> host RX)"),
    8:  ((14, 12), "GND + FORCEON", "signal ground"),
    9:  ((),       None,            "not connected"),
    10: ((),       None,            "not connected"),
}
TRACED_GROUND_PIN = 8
TRACED_UNKNOWN_PINS = [p for p, (u, _, _) in TRACED_PINOUT.items() if u is None]

# Pins that will destroy a Bus Pirate input if touched while the camera is
# powered. LEMO 7 is a MAX3221 DOUT: an RS-232 driver output idling at -5..-12V
# against a 1.2-5V tolerant buffer. `live` refuses to map these at all rather
# than relying on the operator's DMM readings alone.
HOSTILE_PINS = {
    7: "MAX3221 DOUT (U3 pin 13) — RS-232 driver output, idles at -5..-12V",
}

# Default output locations, resolved from this file (never cwd).
DEFAULT_LOG_DIR = _HERE.parent / "reverse" / "build_32" / "captures"
DEFAULT_REPORT_DIR = _HERE.parent / "reverse" / "build_32" / "camera_reports"


# ---------------------------------------------------------------------------
# console helpers (mirrors upgrade_bypass_test.py conventions)
# ---------------------------------------------------------------------------
def _utc() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


class Logger:
    """Tee writer: everything goes to stdout and to a capture file."""

    def __init__(self, path):
        self.path = str(path)
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        self._fh = open(self.path, "w", encoding="utf-8")
        self.log(f"# lemo_pinout_probe.py capture — {_utc()}")

    def log(self, msg: str = ""):
        print(msg)
        self._fh.write(msg + "\n")
        self._fh.flush()

    def close(self):
        self._fh.close()


_LOG = None  # set by main(); `out()` tees through it when present


def out(msg: str = ""):
    if _LOG is not None:
        _LOG.log(msg)
    else:
        print(msg)


def banner(msg):
    out("\n" + "=" * 72 + f"\n{msg}\n" + "=" * 72)


def confirm(prompt):
    """Block until the operator confirms a manual step. 'q' aborts the run."""
    out("\n>>> " + prompt)
    ans = input("    [Enter] when done, or 'q' to abort: ").strip().lower()
    if ans == "q":
        out("[abort] operator aborted.")
        sys.exit(2)


def confirm_and_verify(prompt, verify_fn, *, retries=2):
    """Operator does a step, confirms, then we VERIFY before proceeding. On a
    failed verification, re-prompt (up to `retries`) rather than press on."""
    for attempt in range(retries + 1):
        confirm(prompt)
        try:
            if verify_fn():
                return True
            out("[verify] check did not pass.")
        except Exception as e:
            out(f"[verify] error: {e}")
        if attempt < retries:
            out("[verify] let's retry that step.")
    out("[abort] step could not be verified.")
    sys.exit(3)


# ---------------------------------------------------------------------------
# Response parsers -- pure functions, exercised by the `parsers` subcommand
# ---------------------------------------------------------------------------
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

_RE_PIN_STATE = re.compile(r"IO(\d+)\s+set to (INPUT|OUTPUT):\s*(\d)", re.I)
_RE_VOLTS = re.compile(r"Volts on IO(\d+):\s*(-?[\d.]+)\s*V", re.I)
_RE_FREQ = re.compile(r"Frequency IO(\d+):.*?\((-?[\d.]+)Hz\)"
                      r"(?:.*?Duty cycle:\s*([\d.]+)\s*%)?", re.I | re.S)
_RE_PULLUPS = re.compile(r"Pull-?up resistors:\s*(Enabled|Disabled)", re.I)
_RE_VOLTS_FALLBACK = re.compile(r"\bIO(\d+)\b[^\n]*?(-?\d+\.\d+)\s*V", re.I)


def strip_ansi(s: str) -> str:
    return _ANSI.sub("", s)


def parse_pin_state(text: str, pin: int | None = None):
    """`IO3 set to INPUT: 0` -> (3, 'INPUT', 0). None if absent."""
    for m in _RE_PIN_STATE.finditer(strip_ansi(text)):
        n = int(m.group(1))
        if pin is None or n == pin:
            return n, m.group(2).upper(), int(m.group(3))
    return None


def parse_volts(text: str, pin: int | None = None):
    """`Volts on IO1: 3.2V` -> 3.2. Falls back to the full `v` report layout."""
    t = strip_ansi(text)
    for m in _RE_VOLTS.finditer(t):
        if pin is None or int(m.group(1)) == pin:
            return float(m.group(2))
    for m in _RE_VOLTS_FALLBACK.finditer(t):
        if pin is None or int(m.group(1)) == pin:
            return float(m.group(2))
    return None


def parse_freq(text: str, pin: int | None = None):
    """`Frequency IO7: 12.40KHz 80.65us (12400Hz), Duty cycle: 35.0%`
    -> (12400.0, 35.0). Duty may be None."""
    for m in _RE_FREQ.finditer(strip_ansi(text)):
        if pin is None or int(m.group(1)) == pin:
            duty = float(m.group(3)) if m.group(3) else None
            return float(m.group(2)), duty
    return None


def parse_pullups(text: str):
    """`Pull-up resistors: Enabled (10Kohms @ 3.3V)` -> True/False/None."""
    m = _RE_PULLUPS.search(strip_ansi(text))
    return None if not m else m.group(1).lower() == "enabled"


# ---------------------------------------------------------------------------
# Bus Pirate transport
# ---------------------------------------------------------------------------
class BPError(Exception):
    pass


class BusPirate:
    """Bus Pirate 5/6 terminal-mode client.

    Commands are matched by regex-searching the whole accumulated response
    rather than by synchronising on the prompt: the firmware paints a colour
    status bar and redraws the toolbar, so strict prompt sync is fragile while
    the response lines themselves are stable and unambiguous.
    """

    def __init__(self, port: str, timeout: float = 3.0):
        import serial  # lazy: only the hardware paths need pyserial
        self.port = port
        self.timeout = timeout
        self.ser = serial.Serial(port, 115200, timeout=0.2)
        self.channels: list[int] = []
        self._sent: list[str] = []          # audit trail, used by the safety tests
        time.sleep(0.2)
        self._drain()

    # -- plumbing ----------------------------------------------------------
    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    def _drain(self):
        self.ser.reset_input_buffer()
        end = time.time() + 0.3
        while time.time() < end:
            if not self.ser.read(4096):
                break

    def send(self, cmd: str, *, pattern: re.Pattern | None = None,
             settle: float = 0.25) -> str:
        """Send one command; return everything read back.

        `A ` (drive a pin high) is refused here rather than merely avoided by
        callers, so the never-source-current invariant cannot be broken by a
        future edit somewhere else in the file.
        """
        if re.match(r"^\s*A[\s.]", cmd):
            raise BPError(f"refusing to drive a pin HIGH ({cmd!r}); this script "
                          "only ever sinks current -- see the SAFETY docstring")
        self._sent.append(cmd)
        self.ser.reset_input_buffer()
        self.ser.write((cmd + "\r\n").encode())
        self.ser.flush()

        buf, deadline = "", time.time() + self.timeout
        while time.time() < deadline:
            chunk = self.ser.read(4096)
            if chunk:
                buf += chunk.decode("utf-8", "replace")
                if pattern and pattern.search(strip_ansi(buf)):
                    break
            elif buf:
                time.sleep(settle)
                if not self.ser.in_waiting:
                    break
        return buf

    # -- primitives --------------------------------------------------------
    def info(self) -> str:
        return self.send("i")

    def mode_hiz(self):
        self.send("m hiz")

    def selftest(self) -> str:
        return self.send("~", settle=1.0)

    def pullups(self, on: bool) -> bool | None:
        r = self.send("P" if on else "p", pattern=_RE_PULLUPS)
        return parse_pullups(r)

    def set_low(self, ch: int) -> int | None:
        r = self.send(f"a {ch}", pattern=_RE_PIN_STATE)
        st = parse_pin_state(r, ch)
        return None if st is None else st[2]

    def set_input(self, ch: int) -> int | None:
        r = self.send(f"@ {ch}", pattern=_RE_PIN_STATE)
        st = parse_pin_state(r, ch)
        return None if st is None else st[2]

    def volts(self, ch: int) -> float | None:
        r = self.send(f"> v.{ch}", pattern=_RE_VOLTS)
        v = parse_volts(r, ch)
        if v is None:                       # fall back to the full report
            v = parse_volts(self.send("v"), ch)
        return v

    def freq(self, ch: int):
        if ch not in FREQ_CHANNELS:
            return None
        return parse_freq(self.send(f"f {ch}", pattern=_RE_FREQ), ch)

    def discover_channels(self) -> list[int]:
        """Learn the real channel numbering instead of hardcoding it -- the docs
        show both `BIO0` (self-test) and `IO1` (commands)."""
        found = []
        for ch in range(0, 9):
            if self.set_input(ch) is not None:
                found.append(ch)
        self.channels = found
        return found

    def all_inputs(self):
        for ch in self.channels:
            self.set_input(ch)

    def safe_state(self):
        """Leave the instrument inert: everything input, pull-ups off, HiZ."""
        try:
            self.all_inputs()
            self.pullups(False)
            self.mode_hiz()
        except Exception:
            pass


def autodetect_port(explicit: str | None = None) -> str:
    """Find the Bus Pirate's TERMINAL CDC port by asking each candidate `i`.

    The BP exposes two CDC ports (terminal + binmode) and their order is not
    guaranteed, so identify by response rather than by device index or VID/PID.
    """
    if explicit:
        return explicit
    import serial
    cands = sorted(glob.glob("/dev/ttyACM*")) + sorted(glob.glob("/dev/ttyUSB*"))
    if not cands:
        sys.exit("[FAIL] no /dev/ttyACM* or /dev/ttyUSB* found. Is the Bus Pirate "
                 "plugged in? (`dmesg | tail` after plugging it in)")
    for dev in cands:
        try:
            with serial.Serial(dev, 115200, timeout=0.4) as s:
                s.write(b"\r\ni\r\n")
                s.flush()
                time.sleep(0.5)
                txt = strip_ansi(s.read(8192).decode("utf-8", "replace"))
            if "bus pirate" in txt.lower():
                return dev
        except Exception:
            continue
    sys.exit(f"[FAIL] none of {cands} identified as a Bus Pirate. Pass --port "
             "explicitly, and note the BP exposes TWO CDC ports -- you want the "
             "terminal one (the other is binmode/SUMP).")


# ---------------------------------------------------------------------------
# Hookup scheduling
# ---------------------------------------------------------------------------
def cover_schedule(pins: list[int], k: int) -> list[tuple[int, ...]]:
    """Groups of <=k pins such that every unordered pin pair shares a group.

    10 pins on 8 channels is C(10,2)=45 pairs against 28 per hookup, so the
    matrix cannot be taken in one pass. Greedy set cover; for the sizes here it
    lands on the optimal 3 passes.
    """
    if len(pins) <= k:
        return [tuple(pins)]
    need = {frozenset(p) for p in itertools.combinations(pins, 2)}
    sched: list[tuple[int, ...]] = []
    while need:
        group: list[int] = []
        while len(group) < k:
            rest = [p for p in pins if p not in group]
            if not rest:
                break
            if group:
                cand = max(rest, key=lambda p: sum(
                    1 for q in group if frozenset((p, q)) in need))
                gain = sum(1 for q in group if frozenset((cand, q)) in need)
                if gain == 0:
                    break
            else:
                cand = max(rest, key=lambda p: sum(
                    1 for q in pins if q != p and frozenset((p, q)) in need))
            group.append(cand)
        covered = {frozenset(p) for p in itertools.combinations(group, 2)}
        if not (need & covered):
            break                            # no progress possible; stop cleanly
        need -= covered
        sched.append(tuple(sorted(group)))
    return sched


# ---------------------------------------------------------------------------
# Measurement
# ---------------------------------------------------------------------------
def idle_sweep(bp: BusPirate, mapping: dict[int, int]):
    """All channels input with pull-ups on, nothing driven.

    Pins that still read ~0V have a hard path to the ground lead -- that is how
    the shell/GND conductor identifies itself. The rest float to Vpu, which we
    then use as the calibration reference instead of assuming 3.3V.
    """
    bp.all_inputs()
    bp.pullups(True)
    time.sleep(0.1)
    volts = {}
    for lemo, ch in mapping.items():
        volts[lemo] = bp.volts(ch)
    good = [v for v in volts.values() if v is not None]
    if not good:
        raise BPError("no voltage readings at all -- is the Bus Pirate in a mode "
                      "that has claimed the IO pins? try `m hiz` in its terminal")
    vpu = sorted(good)[len(good) // 2]        # median of the floating pins
    grounded = [p for p, v in volts.items()
                if v is not None and v < GROUNDED_MAX_VOLTS]
    return volts, vpu, grounded


def ohms_from_volts(v: float, vpu: float, k: int) -> float:
    """R = Rpu_eff * V/(Vpu-V), with Rpu_eff = 10k/k for k paralleled pull-ups."""
    if v is None or vpu <= 0:
        return float("inf")
    if v >= vpu - 1e-6:
        return float("inf")
    rpu_eff = PULLUP_OHMS / max(k, 1)
    return max(rpu_eff * v / (vpu - v), 0.0)


def bucket_of(ohms: float) -> str:
    if ohms < BONDED_MAX_OHMS:
        return BONDED
    if ohms < COUPLED_MAX_OHMS:
        return COUPLED
    return OPEN


def continuity_pass(bp: BusPirate, mapping: dict[int, int], vpu: float, log=out):
    """Drive each channel low in turn and read every other channel.

    Both directions of every pair are measured. Agreement is evidence the model
    holds; disagreement is flagged rather than averaged away.
    """
    cells: dict[frozenset, dict] = {}
    lemos = sorted(mapping)
    for drv in lemos:
        bp.all_inputs()
        bp.pullups(True)
        bp.set_low(mapping[drv])
        time.sleep(0.05)

        raw = {}
        for other in lemos:
            if other == drv:
                continue
            ch = mapping[other]
            raw[other] = (bp.set_input(ch), bp.volts(ch))

        # k = how many pins this driver pulled down => how many pull-ups are in
        # parallel on that node. Needed before any resistance can be derived.
        pulled = [p for p, (_, v) in raw.items()
                  if v is not None and v < vpu * 0.5]
        k = max(len(pulled), 1)

        for other, (dig, v) in raw.items():
            ohms = ohms_from_volts(v, vpu, k if other in pulled else 1)
            key = frozenset((drv, other))
            cells.setdefault(key, {"a": min(key), "b": max(key),
                                   "readings": [], "shared_node": k > 1})
            cells[key]["readings"].append(
                {"driver": drv, "sense": other, "volts": v, "digital": dig,
                 "ohms": ohms, "k": k if other in pulled else 1})
        log(f"  drove LEMO {drv:2d} -> pulled down: "
            f"{sorted(pulled) if pulled else 'none'}")

    bp.all_inputs()
    bp.pullups(False)

    for c in cells.values():
        c["asymmetric"] = _asymmetric(c["readings"])
        rs = [r["ohms"] for r in c["readings"]]
        c["ohms"] = min(rs)
        c["bucket"] = bucket_of(c["ohms"])
    return cells


def _asymmetric(readings) -> bool:
    """True if the two drive directions disagree about a pair.

    The pull-up divider model assumes a passive path, so A->B and B->A must
    agree. They will not if something active (a protection diode, a biased
    transceiver output) sits between the pins, and that is worth flagging rather
    than quietly taking the minimum. Works regardless of how many hookup passes
    contributed readings, since a pair measured in two passes has four of them.
    """
    rs = [r["ohms"] for r in readings]
    if len(rs) < 2:
        return False
    finite = [r for r in rs if r != float("inf")]
    if not finite:
        return False                       # open in every direction: consistent
    if len(finite) != len(rs):
        return True                        # conductive one way, open the other
    lo, hi = min(finite), max(finite)
    return hi > 2 * max(lo, 1e-9)


def union_find_nodes(pins: list[int], cells: dict) -> list[list[int]]:
    """Group pins into electrical nodes joined by BONDED cells."""
    parent = {p: p for p in pins}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for c in cells.values():
        if c["bucket"] == BONDED:
            ra, rb = find(c["a"]), find(c["b"])
            if ra != rb:
                parent[ra] = rb
    groups: dict[int, list[int]] = {}
    for p in pins:
        groups.setdefault(find(p), []).append(p)
    return sorted((sorted(g) for g in groups.values()), key=lambda g: g[0])


def classify(pins, cells, grounded):
    """Decide what the connector is, from the node structure."""
    nodes = union_find_nodes(pins, cells)
    pairs = [n for n in nodes if len(n) == 2]
    bigger = [n for n in nodes if len(n) > 2]
    signal_pairs = [p for p in pairs if not (set(p) & set(grounded))]
    # A pin with no bonded partner is only "unconnected" if it is also not the
    # ground/shield conductor -- otherwise the shell gets reported as unpopulated.
    unpaired = [n[0] for n in nodes if len(n) == 1 and n[0] not in grounded]

    if bigger:
        verdict = "AMBIGUOUS"
        why = (f"found node(s) of >2 pins {bigger} -- probe tips shorting "
               f"adjacent contacts is the usual cause; re-seat and re-run")
    elif len(signal_pairs) >= 2:
        verdict = "ETHERNET"
        why = (f"{len(signal_pairs)} transformer-coupled differential pairs, "
               f"DC-isolated from the ground lead -- that is magnetics, and "
               f"magnetics means 10/100 Ethernet")
    elif len(signal_pairs) == 1:
        verdict = "AMBIGUOUS"
        why = ("exactly one bonded pair. A single winding could be half a "
               "magnetics module with the other pair unpopulated, or a relay/"
               "inductor. Not enough to call it Ethernet")
    else:
        verdict = "NOT-ETHERNET"
        why = ("no bonded pairs anywhere. Every pin is high-impedance to every "
               "other, which is what an RS-232/RS-422/LVDS transceiver looks "
               "like. There are no Ethernet magnetics behind this connector")
    return {"verdict": verdict, "why": why, "nodes": nodes,
            "pairs": pairs, "signal_pairs": signal_pairs,
            "unpaired": unpaired, "grounded": sorted(grounded)}


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def render_matrix(pins, cells, log=out):
    log("\nContinuity matrix (min resistance, both drive directions):")
    hdr = "      " + "".join(f"{p:>9d}" for p in pins)
    log(hdr)
    for a in pins:
        row = f"  {a:2d}  "
        for b in pins:
            if a == b:
                row += f"{'--':>9}"
                continue
            c = cells.get(frozenset((a, b)))
            if c is None:
                row += f"{'?':>9}"
            elif c["ohms"] == float("inf"):
                row += f"{'open':>9}"
            elif c["ohms"] < 1000:
                row += f"{c['ohms']:>8.1f}R"
            else:
                row += f"{c['ohms'] / 1000:>8.1f}k"
        log(row)
    flagged = [f"{c['a']}-{c['b']}" for c in cells.values() if c.get("asymmetric")]
    if flagged:
        log(f"\n  [warn] direction-asymmetric cells: {', '.join(flagged)} "
            f"(the divider model assumes a passive path; re-measure by hand)")
    shared = [f"{c['a']}-{c['b']}" for c in cells.values() if c.get("shared_node")]
    if shared:
        log(f"  [warn] shared-node pull-up correction applied to: "
            f"{', '.join(shared)} — treat those resistances as approximate")


def render_verdict(cl, n_pins=None, log=out):
    banner("CLASSIFICATION")
    log(f"  nodes         : {cl['nodes']}")
    log(f"  bonded pairs  : {cl['pairs'] or 'none'}")
    log(f"  grounded pins : {cl['grounded'] or 'none'}")
    log(f"  unpaired pins : {cl['unpaired'] or 'none'}")
    log("")
    log(f"  => {cl['verdict']}")
    log(f"  => {cl['why']}")

    if cl["verdict"] == "ETHERNET":
        sp = cl["signal_pairs"]
        # A 10/100 PHY uses only RJ45 1,2 and 3,6. Any further pairs found go to
        # 4,5 and 7,8 so the cable is also usable on gigabit-capable hardware.
        rj = [(1, 2), (3, 6), (4, 5), (7, 8)]
        log("")
        log("  Cable to build:")
        for i, pair in enumerate(sp[:4]):
            note = "" if i < 2 else "   (spare; only used above 100 Mbit)"
            log(f"    LEMO {pair[0]},{pair[1]:<4} -> RJ45 {rj[i][0]},{rj[i][1]}"
                f"{note}")
        if cl["grounded"]:
            log(f"    LEMO {cl['grounded'][0]:<6} -> RJ45 shell (shield/drain)")
        else:
            log("    (no pin read as grounded — bond the RJ45 shell to the LEMO "
                "backshell)")
        log("  Pair ORDER does not matter: any modern NIC or switch does "
            "Auto-MDI-X.")
        log("  Polarity within a pair is auto-corrected by 10BASE-T; if the link "
            "does not")
        log("  come up at all, swap the two wires of one pair and retry.")
        log("")
        log("  Then: host to 192.168.0.1/24, and")
        log("    python3 firmware/scripts/wdb_probe.py --read 0xE9C4BC   "
            "# expect 0x00004321")
    elif cl["verdict"] == "NOT-ETHERNET":
        log("")
        if n_pins == 10:
            log("  This is the EXPECTED result for J5: it is RS-232 (U3 = "
                "MAX3221), traced")
            log("  2026-08-16. See TRACED_PINOUT. Ethernet, and with it WDB on "
                "UDP 17185,")
            log("  is not reachable through this connector.")
        else:
            log("  No magnetics behind this connector either. If you are hunting "
                "the Laird")
            log("  RD1-ENET 9-pin Ethernet LEMO, keep going: J5 (10-pin) is "
                "already ruled")
            log("  out by trace, so the Ethernet port is elsewhere on the body — "
                "or absent.")

    if n_pins == 10 and cl["verdict"] in ("ETHERNET", "NOT-ETHERNET"):
        _render_trace_check(cl, log)


def _render_trace_check(cl, log=out):
    """Score the measurement against the 2026-08-16 copper trace.

    Two independent methods agreeing is what makes a pinout safe to build a
    cable from; a disagreement means one of them is wrong and neither should be
    trusted until it is resolved.
    """
    log("")
    log("  vs the 2026-08-16 copper trace (TRACED_PINOUT):")

    checks = []
    checks.append(("no bonded pairs (a MAX3221 has no pin-to-pin path)",
                   not cl["pairs"]))
    checks.append((f"LEMO {TRACED_GROUND_PIN} reads as ground",
                   TRACED_GROUND_PIN in cl["grounded"]))
    # An unwired pin has no bonded partner and is not grounded, which is exactly
    # what `unpaired` means.
    nc = [p for p, (u, _, _) in TRACED_PINOUT.items() if u == ()]
    checks.append((f"LEMO {nc} unpopulated",
                   all(p in cl["unpaired"] for p in nc)))
    for label, ok in checks:
        log(f"    [{'ok' if ok else 'MISMATCH'}] {label}")

    if not all(ok for _, ok in checks):
        log("")
        log("  => measurement and trace DISAGREE. Do not build a cable from "
            "either until")
        log("     the disagreement is resolved — re-seat the breakout and "
            "re-measure first.")
        return

    log("")
    log("  Untraced pins, bucketed by this measurement:")
    for p in TRACED_UNKNOWN_PINS:
        if p in cl["grounded"]:
            what = "tied to ground — a drain/shield or a second GND return"
        elif any(p in pair for pair in cl["pairs"]):
            partner = next(q for pair in cl["pairs"] if p in pair
                           for q in pair if q != p)
            what = f"bonded to LEMO {partner} — trace both to their common node"
        else:
            what = ("open — a driven signal or a rail. Measure it POWERED "
                    "(`live`) to tell which")
        log(f"    LEMO {p}: {what}")

    log("")
    log("  Cable to build (3-wire RS-232 to a DE-9 / USB-serial adapter):")
    log("    LEMO 1  <- adapter TXD   (DE-9 pin 3)   camera RX,  U3 RIN")
    log("    LEMO 7  -> adapter RXD   (DE-9 pin 2)   camera TX,  U3 DOUT")
    log("    LEMO 8  -- adapter GND   (DE-9 pin 5)")
    log("  These are true RS-232 levels, NOT logic level: use a real transceiver")
    log("  adapter, never a 3.3V FTDI/UART cable.")
    log("")
    log("  U3 pin 12 FORCEON is tied to GND, so the MAX3221 auto-power-down is")
    log("  ARMED: with FORCEOFF high the driver stays disabled until a valid "
        "RS-232")
    log("  level appears on RIN. A listen-only cable can therefore look dead. "
        "Wire")
    log("  LEMO 1 and assert the adapter's TX before concluding the port is off.")
    log("")
    log("  Then: python3 firmware/scripts/probe_serial.py --port /dev/ttyUSB0 "
        "--listen 30")
    log("  while power-cycling, then the active matrix for a VxWorks shell.")


def _jsonable(x):
    """inf -> None. json.dumps would emit a bare `Infinity`, which every JSON
    parser except Python's rejects, and this report is meant to be consumable."""
    if isinstance(x, float) and x == float("inf"):
        return None
    if isinstance(x, dict):
        return {k: _jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_jsonable(v) for v in x]
    return x


def write_report(args, report: dict, log=out) -> int:
    outdir = Path(args.out) / args.id
    outdir.mkdir(parents=True, exist_ok=True)
    stamp = report["timestamp"].replace(":", "").replace("-", "")
    jpath = outdir / f"lemo_pinout_{stamp}.json"
    jpath.write_text(json.dumps(_jsonable(report), indent=2, default=str))
    mpath = outdir / f"lemo_pinout_{stamp}.md"
    mpath.write_text(_render_md(report))
    log(f"\n[*] report written:\n    {jpath}\n    {mpath}")
    return 0


def _render_md(r: dict) -> str:
    L = [f"# LEMO pinout probe — {r['camera_id']}", "",
         f"- when: {r['timestamp']}",
         f"- phase: {r.get('phase')}",
         f"- connector: {r.get('n_pins')}-pin",
         f"- instrument: {r.get('instrument')}", ""]
    cl = r.get("classification")
    if cl:
        L += ["## Verdict", "",
              f"**{cl['verdict']}** — {cl['why']}", "",
              f"- nodes: `{cl['nodes']}`",
              f"- bonded pairs: `{cl['pairs']}`",
              f"- grounded pins: `{cl['grounded']}`",
              f"- unpaired pins: `{cl.get('unpaired')}`", ""]
    if r.get("idle_volts"):
        L += ["## Idle sweep (pull-ups on, nothing driven)", "",
              "| LEMO pin | volts |", "|---|---|",
              *[f"| {k} | {v} |" for k, v in sorted(r["idle_volts"].items())],
              "", f"Vpu (self-calibrated): {r.get('vpu')} V", ""]
    if r.get("cells"):
        L += ["## Continuity matrix", "",
              "| LEMO a | LEMO b | ohms | bucket | flags |", "|---|---|---|---|---|"]
        for c in sorted(r["cells"], key=lambda c: (c["a"], c["b"])):
            flags = ",".join(f for f, on in
                             (("asym", c.get("asymmetric")),
                              ("shared-node", c.get("shared_node"))) if on)
            ohms = ("open" if c["ohms"] in (None, float("inf"))
                    else f"{c['ohms']:.1f}")
            L += [f"| {c['a']} | {c['b']} | {ohms} | {c['bucket']} | {flags} |"]
        L += [""]
    if r.get("dmm"):
        L += ["## DMM safety gate (pin → chassis, camera powered)", "",
              "| LEMO pin | volts |", "|---|---|",
              *[f"| {k} | {v} |" for k, v in sorted(r["dmm"].items())], ""]
    if r.get("live_volts"):
        L += ["## Powered voltage sweep (Bus Pirate, pull-ups OFF)", "",
              "| LEMO pin | volts |", "|---|---|",
              *[f"| {k} | {v} |" for k, v in sorted(r["live_volts"].items())], ""]
    if r.get("link_pulse"):
        L += ["## Link-pulse detection (frequency counter)", "",
              "| LEMO pin | Hz | duty % |", "|---|---|---|",
              *[f"| {k} | {v.get('hz')} | {v.get('duty')} |"
                for k, v in sorted(r["link_pulse"].items())], ""]
    notes = {k: v for k, v in r.items() if k.startswith("note")}
    if notes:
        L += ["## Notes", *[f"- {k}: {v}" for k, v in notes.items()], ""]
    return "\n".join(L)


# ---------------------------------------------------------------------------
# Operator-facing hookup flow
# ---------------------------------------------------------------------------
def print_wiring(group, channels, log=out):
    log("\n  Wire the Bus Pirate to the LEMO breakout like this:")
    log("    BP channel   LEMO pin")
    for ch, lemo in zip(channels, group):
        log(f"    IO{ch:<10d} {lemo}")
    log(f"    GND          shell / camera chassis")


def run_passes(bp, args, report, log=out):
    """Walk the hookup schedule, measuring each pass and merging the results."""
    pins = list(range(1, args.pins + 1))
    sched = cover_schedule(pins, len(bp.channels))
    log(f"\n[*] {args.pins} pins on {len(bp.channels)} channels "
        f"=> {len(sched)} hookup pass(es)")

    all_cells: dict[frozenset, dict] = {}
    idle_volts: dict[int, float] = {}
    grounded: set[int] = set()
    vpu = None

    for i, group in enumerate(sched, 1):
        banner(f"HOOKUP PASS {i} of {len(sched)}  —  LEMO pins {list(group)}")
        print_wiring(group, bp.channels, log)
        mapping = {lemo: ch for lemo, ch in zip(group, bp.channels)}

        def verify():
            nonlocal vpu
            v, vp, gnd = idle_sweep(bp, mapping)
            if vp is None or vp < 1.0:
                log(f"[verify] Vpu reads {vp} V — pull-ups are not reaching the "
                    f"pins; check the ground lead.")
                return False
            idle_volts.update({k: x for k, x in v.items() if x is not None})
            grounded.update(gnd)
            vpu = vp
            log(f"  Vpu = {vp:.2f} V; grounded pins this pass: "
                f"{sorted(gnd) if gnd else 'none'}")
            if i > 1 and all_cells:
                # prove the rewire: re-measure a pair we already know.
                known = next((c for c in all_cells.values()
                              if c["a"] in group and c["b"] in group), None)
                if known:
                    sub = {known["a"]: mapping[known["a"]],
                           known["b"]: mapping[known["b"]]}
                    again = continuity_pass(bp, sub, vp, log=lambda *_: None)
                    got = again[frozenset((known["a"], known["b"]))]["bucket"]
                    if got != known["bucket"]:
                        log(f"[verify] LEMO {known['a']}-{known['b']} was "
                            f"{known['bucket']}, now reads {got} — the wiring "
                            f"does not match what was asked for.")
                        return False
                    log(f"  re-check LEMO {known['a']}-{known['b']} = {got} "
                        f"(matches pass 1) [ok]")
            return True

        confirm_and_verify(
            f"Connect BP IO{bp.channels[0]}..IO{bp.channels[len(group) - 1]} to "
            f"LEMO pins {list(group)} as tabulated above,\n"
            f"    and the BP GND lead to the connector shell. CAMERA MUST BE OFF.",
            verify)

        cells = continuity_pass(bp, mapping, vpu, log=log)
        for key, c in cells.items():
            if key in all_cells:
                all_cells[key]["readings"].extend(c["readings"])
                rs = [r["ohms"] for r in all_cells[key]["readings"]]
                all_cells[key]["ohms"] = min(rs)
                all_cells[key]["bucket"] = bucket_of(all_cells[key]["ohms"])
            else:
                all_cells[key] = c

    report["idle_volts"] = idle_volts
    report["vpu"] = vpu
    report["cells"] = list(all_cells.values())
    return pins, all_cells, sorted(grounded)


# ---------------------------------------------------------------------------
# subcommands
# ---------------------------------------------------------------------------
def cmd_selftest(args):
    banner("BUS PIRATE SELF-TEST")
    out("The firmware requires that NOTHING is connected to the Bus Pirate for")
    out("this test — every IO pin is driven and cross-checked against its")
    out("neighbours, so an attached connector will report false failures.")
    confirm("DISCONNECT every wire from the Bus Pirate.")

    port = autodetect_port(args.port)
    out(f"[ok]   Bus Pirate terminal port: {port}")
    bp = BusPirate(port, timeout=args.timeout)
    try:
        info = strip_ansi(bp.info())
        for line in info.splitlines():
            if line.strip():
                out("  " + line.strip())
        out("\n[*] running `~` (this takes a few seconds) ...")
        res = strip_ansi(bp.selftest())
        for line in res.splitlines():
            if line.strip():
                out("  " + line.strip())
        fails = [l.strip() for l in res.splitlines()
                 if re.search(r"\b(FAIL|ERROR)\b", l, re.I)]
        if fails:
            out(f"\n[FAIL] self-test reported {len(fails)} failure(s):")
            for f in fails:
                out("  " + f)
            out("  Do not trust any measurement from this unit until it passes.")
            return 1
        out("\n[PASS] self-test clean — the instrument can be trusted.")
        out("Next: prove the METHOD on a known-good RJ45 jack with magnetics:")
        out("  lemo_pinout_probe.py matrix --pins 8 --id control-rj45")
        return 0
    finally:
        bp.safe_state()
        bp.close()


def cmd_matrix(args):
    banner("CONTINUITY MATRIX  —  CAMERA MUST BE OFF")
    out("This phase drives Bus Pirate pins LOW and senses through 10k pull-ups.")
    out("It never sources current into the camera, so an unpowered board cannot")
    out("be back-fed. Do not run it on a powered connector — use `live` for that.")

    port = autodetect_port(args.port)
    out(f"\n[ok]   Bus Pirate terminal port: {port}")
    bp = BusPirate(port, timeout=args.timeout)
    report = {"camera_id": args.id, "timestamp": _utc(), "phase": "matrix",
              "n_pins": args.pins, "instrument": f"Bus Pirate @ {port}",
              "note_method": "resistance derived from 10k pull-up divider; "
                             "Vpu self-calibrated from floating pins"}
    try:
        bp.mode_hiz()
        chans = bp.discover_channels()
        if len(chans) < 2:
            out(f"[FAIL] only discovered channels {chans}. Is the Bus Pirate in a "
                f"protocol mode that has claimed its pins? Send `m hiz` in its "
                f"terminal and retry.")
            return 1
        out(f"[ok]   {len(chans)} IO channels: {chans}")
        report["channels"] = chans

        confirm(f"Camera POWERED OFF, battery/mains removed, and the LEMO "
                f"breakout seated.\n"
                f"    You are probing a {args.pins}-pin connector.")

        pins, cells, grounded = run_passes(bp, args, report)
        render_matrix(pins, cells)
        cl = classify(pins, cells, grounded)
        report["classification"] = cl
        render_verdict(cl, n_pins=args.pins)
        return write_report(args, report)
    finally:
        bp.safe_state()
        bp.close()


def dmm_gate(pins) -> dict:
    """Make the operator screen every pin with a DMM before the BP touches it.

    Bus Pirate IO tolerates 1.2-5V. RS-232 idles at -5..-12V and is one of the
    live hypotheses, so this gate is the difference between a measurement and a
    dead instrument.
    """
    banner("DMM SAFETY GATE — required before the Bus Pirate touches a live pin")
    out("Bus Pirate IO pins tolerate 1.2-5V ONLY. This connector IS RS-232 (see")
    out("TRACED_PINOUT), so at least one pin idles at -5..-12V and will destroy")
    out("the input buffer. Screen every pin by hand first — a DMM is happy at")
    out("-12V, which is exactly why this step is done by hand.")
    out("")
    for p in sorted(set(HOSTILE_PINS) & set(pins)):
        out(f"  Expect LEMO {p} to read NEGATIVE: {HOSTILE_PINS[p]}.")
        out(f"  That reading CONFIRMS the trace. Leave LEMO {p} off the Bus "
            "Pirate breakout;")
        out("  `live` will refuse to map it either way.")
    out("")
    confirm("Camera POWERED ON and idle (NOT recording).\n"
            "    With the DMM, measure HOST chassis -> CAMERA chassis first.\n"
            "    If that is more than a volt or so, stop and sort the grounding "
            "out\n    before connecting anything.")

    readings = {}
    for p in pins:
        while True:
            raw = input(f"    LEMO pin {p:2d} -> chassis, volts (or 's' to skip "
                        f"an unpopulated pin): ").strip().lower()
            if raw == "s":
                readings[p] = None
                break
            try:
                readings[p] = float(raw)
                break
            except ValueError:
                out("      not a number; try again (e.g. 0.02, -11.8)")

    out_of_range = {p: v for p, v in readings.items()
                    if v is not None and not (SAFE_VMIN <= v <= SAFE_VMAX)}
    # An out-of-range reading on a known RS-232 driver output is the expected
    # result and confirms the trace; `live` never maps those pins, so it is not
    # a reason to abort. The same reading anywhere else means the trace is wrong,
    # and then nothing downstream is trustworthy.
    expected = {p: v for p, v in out_of_range.items() if p in HOSTILE_PINS}
    bad = {p: v for p, v in out_of_range.items() if p not in HOSTILE_PINS}

    for p, v in sorted(expected.items()):
        out(f"\n[ok]   LEMO pin {p} reads {v} V — RS-232 idle level, as traced "
            f"({HOSTILE_PINS[p]}).")
        out("       Excluded from the Bus Pirate mapping.")
    if bad:
        out("")
        for p, v in sorted(bad.items()):
            out(f"[FAIL] LEMO pin {p} reads {v} V — outside the Bus Pirate's "
                f"{SAFE_VMIN}..{SAFE_VMAX} V tolerance, and NOT a pin the trace "
                "says should be driven.")
        out("")
        out("Refusing to connect. A -5..-12 V reading is an RS-232 driver output;")
        out("finding one on an untraced pin means TRACED_PINOUT is wrong, so stop")
        out("and re-trace before measuring anything else.")
        sys.exit(4)
    out("\n[ok]   every mappable pin within tolerance")
    return readings


def cmd_live(args):
    if not args.allow_powered:
        sys.exit("refusing to probe a POWERED connector without --allow-powered "
                 "(run `matrix` with the camera off first — that is where the "
                 "answer comes from)")
    banner("POWERED PROBE  —  camera ON")
    pins = list(range(1, args.pins + 1))
    dmm = dmm_gate(pins)

    port = autodetect_port(args.port)
    out(f"\n[ok]   Bus Pirate terminal port: {port}")
    bp = BusPirate(port, timeout=args.timeout)
    report = {"camera_id": args.id, "timestamp": _utc(), "phase": "live",
              "n_pins": args.pins, "instrument": f"Bus Pirate @ {port}",
              "dmm": dmm,
              "note_pullups": "forced OFF for the whole powered phase so we "
                              "never inject 3.3V into a driven line"}
    try:
        bp.mode_hiz()
        chans = bp.discover_channels()
        out(f"[ok]   {len(chans)} IO channels: {chans}")
        bp.all_inputs()
        bp.pullups(False)

        # Hostile pins are dropped before the mapping is built, not merely
        # warned about, so no sequence of operator answers can put a -12V
        # driver output onto a 5V-tolerant buffer.
        mappable = [p for p in pins if p not in HOSTILE_PINS]
        for p in sorted(set(HOSTILE_PINS) & set(pins)):
            out(f"[warn] LEMO {p} excluded from the powered probe: "
                f"{HOSTILE_PINS[p]}")
        report["excluded_pins"] = {p: HOSTILE_PINS[p]
                                   for p in sorted(set(HOSTILE_PINS) & set(pins))}

        group = mappable[:len(chans)]
        mapping = {lemo: ch for lemo, ch in zip(group, chans)}
        print_wiring(group, chans)
        confirm("Connect as tabulated above. Pull-ups are OFF; every BP pin is "
                "an input.\n    Any LEMO pin NOT listed above must be left "
                "disconnected.")

        banner("POWERED VOLTAGE SWEEP")
        live_volts = {}
        for lemo, ch in mapping.items():
            v = bp.volts(ch)
            live_volts[lemo] = v
            out(f"  LEMO {lemo:2d}  (IO{ch})  {v} V")
        report["live_volts"] = live_volts

        banner("LINK-PULSE DETECTION (best effort)")
        out("XEmacLite is built with C_INCLUDE_MDIO=0 and the firmware contains")
        out("no PHY-management code at all, so any PHY out there is strap-")
        out("configured and free-runs auto-negotiation. That means fast link")
        out(f"pulse bursts every 16 ms (~{FLP_HZ} Hz) on the TX pair whenever the")
        out("camera is powered — including on the boot-looping bench unit.")
        out("")
        out("Only odd BP channels have a frequency counter, so this covers "
            f"{list(FREQ_CHANNELS)} only.")
        pulses = {}
        for lemo, ch in mapping.items():
            if ch not in FREQ_CHANNELS:
                continue
            r = bp.freq(ch)
            if r is None:
                out(f"  LEMO {lemo:2d}  (IO{ch})  no reading")
                continue
            hz, duty = r
            pulses[lemo] = {"hz": hz, "duty": duty}
            tag = "  <-- link pulses?" if 0 < hz < 10_000 else ""
            out(f"  LEMO {lemo:2d}  (IO{ch})  {hz} Hz  duty {duty}%{tag}")
        report["link_pulse"] = pulses

        active = [p for p, v in pulses.items() if v["hz"] and v["hz"] > 0]
        out("")
        if len(active) == 2:
            out(f"[ok]   activity on exactly two pins {active} — that is the TX "
                f"pair, and it confirms a live PHY.")
        elif active:
            out(f"[warn] activity on {active}. Expected exactly two pins for a "
                f"differential TX pair.")
        else:
            out("[warn] no frequency reading on any covered pin. This does NOT "
                "disprove a PHY:")
            out("       FLP amplitude into an unterminated pin is marginal "
                "against the")
            out("       buffer threshold. Use the definitive method instead:")
            out("")
            out("         in the BP terminal:  m hiz   then   binmode   -> "
                "option 1 (SUMP)")
            out("         then point PulseView at the BP's SECOND CDC port,")
            out("         62.5 MSPS, trigger on one pin, capture ~40 ms.")
            out("         A 2 ms burst of ~33 narrow pulses repeating every "
                "16 ms is")
            out("         auto-negotiation. Silence on all pins means no PHY.")
        return write_report(args, report)
    finally:
        bp.safe_state()
        bp.close()


CANNED = [
    ("pin_state/input", "IO1 set to INPUT: 0", lambda t: parse_pin_state(t, 1),
     (1, "INPUT", 0)),
    ("pin_state/output", "IO3 set to OUTPUT: 0", lambda t: parse_pin_state(t, 3),
     (3, "OUTPUT", 0)),
    ("volts", "Volts on IO1: 3.2V", lambda t: parse_volts(t, 1), 3.2),
    ("volts/zero", "Volts on IO5: 0.0V", lambda t: parse_volts(t, 5), 0.0),
    ("volts/ansi", "\x1b[32mVolts on IO2: 1.6V\x1b[0m",
     lambda t: parse_volts(t, 2), 1.6),
    ("freq", "Frequency IO7: 12.40KHz 80.65us (12400Hz), Duty cycle: 35.0%",
     lambda t: parse_freq(t, 7), (12400.0, 35.0)),
    ("pullups/on", "Pull-up resistors: Enabled (10Kohms @ 3.3V)",
     parse_pullups, True),
    ("pullups/off", "Pull-up resistors: Disabled", parse_pullups, False),
]


# (name, pins, bonded pairs, grounded pins, expected verdict)
_P10 = list(range(1, 11))
CLASSIFY_CASES = [
    # The 6-conductor Ethernet hypothesis: 2 windings + a shield, 4 unpopulated.
    ("ethernet/2pair", _P10, [(2, 3), (5, 6)], [9], "ETHERNET"),
    # A full 4-pair magnetics module -- what the RJ45 control run must produce.
    ("ethernet/4pair", list(range(1, 9)),
     [(1, 2), (3, 6), (4, 5), (7, 8)], [], "ETHERNET"),
    # RS-232/RS-422: high impedance everywhere, no winding anywhere.
    ("not-ethernet/hiZ", _P10, [], [9, 10], "NOT-ETHERNET"),
    # What J5 must actually produce if the 2026-08-16 trace is right: no
    # windings, LEMO 8 is ground, everything else open.
    ("not-ethernet/j5-traced", _P10, [], [TRACED_GROUND_PIN], "NOT-ETHERNET"),
    # One winding is not enough to call it: could be a relay or a choke.
    ("ambiguous/1pair", _P10, [(2, 3)], [9], "AMBIGUOUS"),
    # A >2-pin node means the probe tips bridged adjacent contacts.
    ("ambiguous/shorted", _P10, [(1, 2), (2, 3)], [], "AMBIGUOUS"),
]


def cmd_parsers(args):
    """Exercise every response parser against canned firmware output.

    Makes the script reviewable and regression-testable with no Bus Pirate and
    no camera attached -- the parsers are the part most likely to rot when the
    firmware changes its output format.
    """
    banner("PARSER CHECKS (no hardware)")
    fails = 0
    for name, text, fn, want in CANNED:
        got = fn(text)
        ok = got == want
        fails += (not ok)
        out(f"  [{'ok' if ok else 'FAIL'}] {name:18} {text[:46]!r:50} -> {got}")
        if not ok:
            out(f"         expected {want}")

    out("")
    # 3 passes is minimal for both 9 and 10 pins on 8 channels: a 2-pass cover
    # would need one pass to contain every pin the other omits, i.e. >8 pins.
    for n, k, expect in ((10, 8, 3), (8, 8, 1), (9, 8, 3)):
        sched = cover_schedule(list(range(1, n + 1)), k)
        covered = set()
        for g in sched:
            covered |= {frozenset(p) for p in itertools.combinations(g, 2)}
        want = {frozenset(p) for p in itertools.combinations(range(1, n + 1), 2)}
        ok = covered == want and len(sched) == expect
        fails += (not ok)
        out(f"  [{'ok' if ok else 'FAIL'}] cover {n} pins on {k} chans -> "
            f"{len(sched)} passes {sched}")
        if covered != want:
            out(f"         MISSING pairs: {sorted(tuple(sorted(p)) for p in want - covered)}")

    out("")
    for v, vpu, k, want in ((0.0007, 3.3, 1, 2.1), (0.049, 3.3, 1, 150.7),
                            (3.3, 3.3, 1, float("inf"))):
        got = ohms_from_volts(v, vpu, k)
        ok = (got == want) if want == float("inf") else abs(got - want) < 1.0
        fails += (not ok)
        out(f"  [{'ok' if ok else 'FAIL'}] ohms({v}V, Vpu={vpu}, k={k}) = "
            f"{got:.1f} -> {bucket_of(got)}")

    out("")
    for name, pins, bonded, grounded, want in CLASSIFY_CASES:
        cells = {}
        for a, b in itertools.combinations(pins, 2):
            o = 1.8 if {a, b} in [set(p) for p in bonded] else float("inf")
            cells[frozenset((a, b))] = {"a": a, "b": b, "ohms": o,
                                        "bucket": bucket_of(o), "readings": []}
        got = classify(pins, cells, grounded)["verdict"]
        ok = got == want
        fails += (not ok)
        out(f"  [{'ok' if ok else 'FAIL'}] classify/{name:22} -> {got}"
            f"{'' if ok else f' (expected {want})'}")

    if args.replay:
        out("")
        text = Path(args.replay).read_text()
        out(f"  replaying {args.replay} ({len(text)} bytes)")
        for label, fn in (("pin_state", parse_pin_state), ("volts", parse_volts),
                          ("freq", parse_freq), ("pullups", parse_pullups)):
            out(f"    {label:10} -> {fn(text)}")

    out("")
    if fails:
        out(f"[FAIL] {fails} parser check(s) failed")
        return 1
    out("[PASS] all parser checks clean")
    return 0


def cmd_report(args):
    """Re-render a saved JSON and score it against the copper trace."""
    r = json.loads(Path(args.json).read_text())
    out(_render_md(r))
    cl = r.get("classification")
    if cl:
        out("")
        out(f"measured pairs  {cl['pairs']}")
        out(f"superseded claim: 4 pairs {DOCUMENTED_PAIRS} on a 9-pin connector "
            f"(unsourced; refuted by the 2026-08-16 trace)")
        if r.get("n_pins") == 10:
            _render_trace_check(cl)
    return 0


# ---------------------------------------------------------------------------
def main():
    # Shared options live on a parent parser so they work on either side of the
    # subcommand -- `matrix --pins 10` is what anyone actually types.
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--port", help="Bus Pirate TERMINAL CDC port "
                                       "(auto-detected by asking each /dev/ttyACM* `i`)")
    common.add_argument("--pins", type=int, default=10,
                        help="conductors in the connector under test "
                             "(default 10; the verified r1mx.db J5 record)")
    common.add_argument("--id", default="bench-broken",
                        help="report key: bench-broken | cam-working-01 | control-rj45")
    common.add_argument("--out", default=str(DEFAULT_REPORT_DIR))
    common.add_argument("--log-dir", default=str(DEFAULT_LOG_DIR))
    common.add_argument("--timeout", type=float, default=3.0)

    ap = argparse.ArgumentParser(description=__doc__, parents=[common],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("selftest", parents=[common],
                       help="prove the instrument (nothing connected)")
    p.set_defaults(func=cmd_selftest)

    p = sub.add_parser("matrix", parents=[common],
                       help="CAMERA OFF: continuity matrix + classification")
    p.set_defaults(func=cmd_matrix)

    p = sub.add_parser("live", parents=[common],
                       help="CAMERA ON: voltage sweep + link pulses "
                            "(requires --allow-powered)")
    p.add_argument("--allow-powered", action="store_true")
    p.set_defaults(func=cmd_live)

    p = sub.add_parser("parsers", parents=[common],
                       help="no hardware: check the response parsers")
    p.add_argument("--replay", help="extra file of captured BP output to parse")
    p.set_defaults(func=cmd_parsers)

    p = sub.add_parser("report", parents=[common],
                       help="re-render a saved JSON report")
    p.add_argument("json")
    p.set_defaults(func=cmd_report)

    args = ap.parse_args()

    global _LOG
    if args.cmd in ("matrix", "live", "selftest"):
        _LOG = Logger(Path(args.log_dir) / f"lemo_pinout_{_stamp()}.log")
    try:
        return args.func(args)
    finally:
        if _LOG is not None:
            _LOG.close()


if __name__ == "__main__":
    sys.exit(main())
