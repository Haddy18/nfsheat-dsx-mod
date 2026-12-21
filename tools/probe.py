#!/usr/bin/env python3
"""Guided telemetry detection for NeedForSpeedHeat.exe (Windows, read-only).

The NFS 2015 memory map does not apply to NFS Heat. This tool finds the NFS
Heat car data step by step, using the gear anchor that the H-Shifter mod
(x0reaxeax/nfsheat-hshifter) already verified:

  gear artifact pattern: 00 00 00 00 00 00 00 00 00 00 00 00 AA 61 1C 3F AA 61 1C 3F
  current gear (u32, 0=R, 1=N, 2=1st, ...) sits at artifact + 0x14.

Typical workflow (start the game, drive in free roam / free driving):

  1. probe.py gear [--watch]
       find the gear artifact and save it to tools/work/gear.json.
  2. probe.py record [--secs 40]
       while driving: accelerate, shift gears, brake, stop. Records the memory
       window around the gear artifact together with the gear value.
  3. probe.py analyze work/window.npz [--around 0x400]
       lists changing floats (rpm / speed / throttle candidates) by offset
       from the gear artifact. Repeat record/analyze around interesting
       offsets (probe.py record ADDR) to zoom in.
  4. probe.py watch ADDR [ADDR ...]
       print live float values at candidate addresses to compare with the HUD.
  5. probe.py fields --rpm ADDR --speed ADDR --idle ADDR --redline ADDR
                     --gear ADDR --throttle ADDR
       stores the chosen addresses (offsets relative to the RPM address, the
       same base the plugin uses).
  6. ptrscan.py scan RPM_ADDR --out work/chains.json
       walks back from the RPM address to fixed locations in NeedForSpeedHeat.exe.
  7. Restart the game, drive, then:
       ptrscan.py check work/chains.json --sig block --keep work/chains-keep.json
  8. probe.py live
       resolve the kept chains and print speed / rpm / gear / throttle live.
  9. probe.py apply --chains work/chains-keep.json --ini ../NFSHeatDualSenseTriggers.ini
       writes the chain and offset map into the plugin ini.

All commands are read-only; nothing is written to the game process.
"""
import argparse
import json
import os
import struct
import sys
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import memscan as ms  # noqa: E402
import ptrscan as ps  # noqa: E402

WORK = ms.WORK
GEAR_JSON = os.path.join(WORK, "gear.json")
FIELDS_JSON = os.path.join(WORK, "fields.json")
GEAR_PATTERN = ps.GEAR_PATTERN
GEAR_OFFSET = ps.GEAR_ARTIFACT_OFFSET
GEAR_NAME = {0: "R", 1: "N"}


def gear_name(g):
    return GEAR_NAME.get(g, str(g - 1))


def find_gear_artifact(mem, pid, verbose=True):
    """Locate the current gear artifact (H-Shifter logic). Returns dict or None."""
    candidates = []
    regs = ms.regions(pid)
    pattern = list(GEAR_PATTERN)
    seen = 0
    for r, (lo, hi, _, _) in enumerate(regs):
        CH = 32 << 20
        for start in range(lo, hi, CH):
            size = min(CH, hi - start)
            buf = mem.read(start, size)
            if not buf:
                continue
            seen += len(buf)
            arr = np.frombuffer(buf, dtype=np.uint8)
            for k in ms.match_pattern(arr, pattern):
                a = start + int(k)
                if (a & 0xF) != 0x4:  # H-Shifter: artifact address ends in 0x4
                    continue
                g = mem.read(a + GEAR_OFFSET, 4)
                if not g or len(g) < 4:
                    continue
                gear = struct.unpack("<I", g)[0]
                if not (1 <= gear <= 9):
                    continue
                candidates.append((a, gear))
                if verbose:
                    print(f"  candidate {a:#014x}  gear {gear_name(gear)}", flush=True)
        if verbose and r and r % 1000 == 0:
            print(f"  ... {r}/{len(regs)} regions, {seen / 2**20:.0f} MiB, {len(candidates)} candidates", flush=True)
    if not candidates:
        return None
    # prefer a candidate whose live memory (a+0x30) changes and static memory (a+0x28) does not
    best = None
    for a, gear in candidates:
        live = is_live(mem, a + 0x30, 0x14)
        static = is_live(mem, a + 0x28, 4)
        if verbose:
            print(f"  {a:#014x}  gear={gear_name(gear)}  live_memory={live}  static_memory={static}")
        if live and not static:
            best = (a, gear)
            break
        if best is None and live:
            best = (a, gear)
    if best is None:
        best = candidates[0]
    all_cands = [{"artifact": a, "gear": g, "gear_addr": a + GEAR_OFFSET} for a, g in candidates]
    return {"artifact": best[0], "gear": best[1], "gear_addr": best[0] + GEAR_OFFSET, "all": all_cands}


def is_live(mem, addr, size, reads=4, delay=0.08):
    first = mem.read(addr, size)
    if first is None:
        return False
    for _ in range(reads - 1):
        time.sleep(delay)
        cur = mem.read(addr, size)
        if cur is not None and cur != first:
            return True
    return False


# ---------------------------------------------------------------- commands
def cmd_info(a):
    ms.cmd_info(a)


def cmd_gear(a):
    pid = ms.find_pid()
    mem = ms.Mem(pid)
    base, _ = ms.module_info(pid)
    print(f"{ms.PROC_NAME} pid {pid} base {base:#x}")
    info = find_gear_artifact(mem, pid)
    if not info:
        mem.close()
        sys.exit("gear artifact not found: are you in the garage / free roam with a car loaded?")
    os.makedirs(WORK, exist_ok=True)
    all_cands = info.get("all", [info])
    json.dump(info, open(GEAR_JSON, "w"), indent=2)
    print(f"gear artifact {info['artifact']:#x}  gear addr {info['gear_addr']:#x}  gear {gear_name(info['gear'])}")
    if len(all_cands) > 1:
        print("all candidates: " + ", ".join(f"{c['artifact']:#x}" for c in all_cands))
    print(f"saved {GEAR_JSON}")
    if a.watch:
        print("watching gear (Ctrl+C to stop)...")
        try:
            while True:
                parts = []
                for c in all_cands:
                    g = mem.read(c["gear_addr"], 4)
                    gear = struct.unpack("<I", g)[0] if g and len(g) >= 4 else -1
                    parts.append(f"{c['artifact']:#x}:{gear_name(gear) if 0 <= gear <= 9 else '?'}")
                print("  " + "  ".join(parts), flush=True)
                time.sleep(a.interval)
        except KeyboardInterrupt:
            print()
    mem.close()


def load_gear_info(arg=None):
    if arg:
        return int(arg, 0)
    if not os.path.exists(GEAR_JSON):
        sys.exit("no gear artifact saved; run 'probe.py gear' first or pass an address")
    return int(json.load(open(GEAR_JSON))["artifact"])


def cmd_record(a):
    addr = load_gear_info(a.addr)
    pid = ms.find_pid()
    mem = ms.Mem(pid)
    start, size = addr - a.before, a.before + a.after
    if size % 4:
        sys.exit("--before + --after must be a multiple of 4")
    win, ref, times = [], [], []
    t0 = time.time()
    last = 0.0
    print(f"recording {size:#x} bytes around {addr:#x} for {a.secs:.0f}s")
    print("drive: accelerate, shift gears, brake, stop. Stay in the same car.")
    try:
        while time.time() - t0 < a.secs:
            t = time.time()
            b = mem.read(start, size)
            g = mem.read(addr + GEAR_OFFSET, 4)
            if b and len(b) == size and g and len(g) >= 4:
                win.append(np.frombuffer(b, dtype=np.uint32).copy())
                ref.append(struct.unpack("<I", g)[0])
                times.append(t - t0)
            if t - last >= 5:
                last = t
                gear = ref[-1] if ref else 0
                print(f"[{t - t0:4.0f}s] {len(win)} samples, gear {gear_name(gear) if gear <= 9 else '?'}", flush=True)
            time.sleep(max(0.0, a.interval - (time.time() - t)))
    finally:
        mem.close()
    if not win:
        sys.exit("no samples")
    out = a.out or os.path.join(WORK, "window.npz")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    np.savez(out, start=start, addr=addr, raw=np.array(win), ref=np.array(ref, dtype=np.int64),
             times=np.array(times))
    print(f"saved {len(win)} samples to {out}")


def classify(lo, hi, rng):
    tags = []
    if -0.05 <= lo and hi <= 1.05 and rng > 0.03:
        tags.append("throttle?")
    if 250 <= lo and hi <= 25000 and rng > 100:
        tags.append("rpm?")
    if -0.5 <= lo and hi <= 160 and rng > 0.3:
        tags.append("speed/wheel?")
    return ",".join(tags)


def cmd_analyze(a):
    d = np.load(a.file)
    start = int(d["start"])
    anchor = int(d["addr"])
    raw = d["raw"]
    ref = d["ref"]
    times = d["times"]
    f = np.ascontiguousarray(raw).view(np.float32)
    u = raw
    n = len(times)
    print(f"{n} samples, {times[-1]:.1f}s, window {start:#x}..{start + raw.shape[1] * 4:#x}, anchor {anchor:#x}")
    gear_changed = len(set(ref.tolist())) > 1
    print(f"gear values seen: {sorted(set(ref.tolist()))} ({'changes' if gear_changed else 'no change - shift gears next time'})")
    # --- changing floats -----------------------------------------------------
    with np.errstate(invalid="ignore"):
        fin = np.all(np.isfinite(f), 0) & (np.max(np.abs(f), 0) < 1e7)
        lo = np.min(f, 0)
        hi = np.max(f, 0)
        rng = hi - lo
    cand = np.nonzero(fin & (rng > a.minrange))[0]
    # skip the gear artifact itself
    gear_slot = (anchor - start) // 4
    cand = [int(k) for k in cand if abs(start + 4 * int(k) - anchor) >= 0x18]
    rows = []
    for k in cand:
        col = f[:, k]
        corr = float("nan")
        if gear_changed and np.std(col) > 0 and np.std(ref) > 0:
            with np.errstate(invalid="ignore", divide="ignore"):
                corr = float(np.corrcoef(col, ref)[0, 1])
        rows.append((float(rng[k]), int(k), float(lo[k]), float(hi[k]), corr, classify(lo[k], hi[k], rng[k])))
    rows.sort(key=lambda r: -r[0])
    step = max(1, n // 10)
    print(f"\n{n_scalar(rows, a.n)} changing floats (showing up to {a.n}), by change range:")
    print(f"  {'offset':>8} {'addr':>14} {'min':>11} {'max':>11} {'corr_gear':>9}  tags                 curve")
    for rngv, k, lo_v, hi_v, corr, tags in rows[: a.n]:
        off = start + 4 * k - anchor
        col = f[:, k]
        curve = " ".join(f"{v:7.2f}" for v in col[::step])
        print(f"  {off:+#8x} {start + 4 * k:#014x} {lo_v:11.3f} {hi_v:11.3f} {corr:9.2f}  {tags:<20} {curve}")
    # --- changing small ints (gear / flags / counters) -----------------------
    irows = []
    for k in range(u.shape[1]):
        col = u[:, k]
        if np.max(col) <= 12 and np.min(col) >= 0 and np.any(col != col[0]):
            off = start + 4 * k - anchor
            if abs(off) < 0x18:
                continue
            irows.append((off, k, col))
    if irows:
        print(f"\nchanging small ints (u32 0..12, up to {min(len(irows), a.ints)}):")
        for off, k, col in irows[: a.ints]:
            curve = " ".join(str(int(v)) for v in col[::step])
            print(f"  {off:+#8x} {start + 4 * k:#014x}  {curve}")


def n_scalar(rows, n):
    return f"{len(rows)}"


def cmd_watch(a):
    pid = ms.find_pid()
    mem = ms.Mem(pid)
    addrs = [int(x, 0) for x in a.addrs]
    base, _ = ms.module_info(pid)
    print("watching (Ctrl+C to stop):")
    for i, ad in enumerate(addrs):
        print(f"  [{i}] {ad:#014x}  {ms.label(base, ad)}")
    try:
        t_end = time.time() + a.secs if a.secs > 0 else 0
        while t_end == 0 or time.time() < t_end:
            vals = []
            for ad in addrs:
                b = mem.read(ad, 4)
                vals.append(struct.unpack("<f", b)[0] if b and len(b) >= 4 else float("nan"))
            print("  " + "  ".join(f"{i}:{v:10.2f}" for i, v in enumerate(vals)), flush=True)
            time.sleep(a.interval)
    except KeyboardInterrupt:
        pass
    mem.close()


def cmd_fields(a):
    """Store the chosen telemetry field addresses; offsets are relative to RPM (block base E)."""
    rpm = int(a.rpm, 0)

    def read_f(addr):
        mem = ms.Mem(ms.find_pid())
        b = mem.read(addr, 4)
        mem.close()
        return struct.unpack("<f", b)[0] if b and len(b) == 4 else None

    fields = {"base": rpm, "rpm": 0}
    for name in ("speed", "idle", "redline", "throttle", "brake", "wheelspeed0", "wheelslip0"):
        val = getattr(a, name)
        if val:
            fields[name] = int(val, 0) - rpm
    if a.gear:
        fields["gear"] = int(a.gear, 0) - rpm
    if a.stride is not None:
        fields["wheelstride"] = a.stride
    os.makedirs(WORK, exist_ok=True)
    json.dump(fields, open(FIELDS_JSON, "w"), indent=2)
    print(f"saved {FIELDS_JSON}:")
    for k, v in fields.items():
        print(f"  {k:12} {v if k == 'base' else f'{v:+#x}' if isinstance(v, int) and k not in ('rpm', 'wheelstride') else v}")
    print("next: ptrscan.py scan " + hex(rpm) + " --out tools/work/chains.json")


def load_fields():
    if not os.path.exists(FIELDS_JSON):
        sys.exit("no tools/work/fields.json; run 'probe.py fields ...' first")
    return json.load(open(FIELDS_JSON))


def read_block(mem, e, f):
    def rf(off):
        b = mem.read(e + off, 4)
        return struct.unpack("<f", b)[0] if b and len(b) == 4 else float("nan")

    def ru(off):
        b = mem.read(e + off, 4)
        return struct.unpack("<I", b)[0] if b and len(b) == 4 else 0

    stride = int(f.get("wheelstride", 0))
    out = dict(rpm=rf(int(f.get("rpm", 0))), speed=rf(int(f["speed"])), idle=rf(int(f["idle"])),
               redline=rf(int(f["redline"])), throttle=rf(int(f["throttle"])), gear=ru(int(f["gear"])))
    if "brake" in f:
        out["brake"] = rf(int(f["brake"]))
    if "wheelspeed0" in f:
        out["wheel"] = [rf(int(f["wheelspeed0"]) + stride * i) for i in range(4)]
    if "wheelslip0" in f:
        out["slip"] = [rf(int(f["wheelslip0"]) + stride * i) for i in range(4)]
    return out


def plausible(v):
    return (300 < v["idle"] < 3000 and 2000 < v["redline"] < 20000 and
            v["gear"] <= 10 and 0 < v["rpm"] < v["redline"] * 1.3 and
            abs(v["speed"]) < 150 and -0.1 <= v["throttle"] <= 1.1 and
            ("brake" not in v or -0.1 <= v["brake"] <= 1.1))


def cmd_live(a):
    f = load_fields()
    chain_file = a.chains or os.path.join(WORK, "chains.json")
    if not os.path.exists(chain_file):
        sys.exit(f"no {chain_file}; run ptrscan.py scan {hex(f['base'])} first")
    chains = json.load(open(chain_file))["chains"]
    chains = sorted(chains, key=lambda c: (len(c), c[0]))
    pid = ms.find_pid()
    mem = ms.Mem(pid)
    base, _ = ms.module_info(pid)
    e = None
    for c in chains:
        t = ps.resolve(mem, base, c)
        if t and plausible(read_block(mem, t, f)):
            e = t
            print("chain " + ms.PROC_NAME + "+" + hex(c[0]) + " -> " + " -> ".join(hex(o) for o in c[1:])
                  + f"  => {e:#x}")
            break
    if e is None:
        mem.close()
        sys.exit("no chain resolved to a plausible telemetry block (are you driving in free roam?)")
    v = read_block(mem, e, f)
    print(f"car: idle {v['idle']:.0f} rpm, redline {v['redline']:.0f}")
    print("   km/h     rpm  gear  thr  wheel FL/FR/RL/RR           slip FL/FR/RL/RR")
    try:
        t_end = time.time() + a.secs if a.secs > 0 else 0
        while t_end == 0 or time.time() < t_end:
            v = read_block(mem, e, f)
            if not plausible(v):
                print("car data went away (menu/loading/car change?)")
                break
            line = f"{v['speed'] * 3.6:7.0f}  {v['rpm']:6.0f}  {gear_name(v['gear']):>4}  {v['throttle']:.2f}"
            if "brake" in v:
                line += f"  {v['brake']:.2f}"
            if "wheel" in v:
                line += "  " + " ".join(f"{w:6.1f}" for w in v["wheel"])
            if "slip" in v:
                line += "   " + " ".join(f"{s:+.2f}" for s in v["slip"])
            print(line, flush=True)
            time.sleep(1.0 / max(1.0, a.hz))
    except KeyboardInterrupt:
        pass
    mem.close()


def cmd_apply(a):
    ini = a.ini or os.path.join(HERE, "..", "NFSHeatDualSenseTriggers.ini")
    ini = os.path.abspath(ini)
    if not os.path.exists(ini):
        sys.exit(f"ini not found: {ini}")
    f = load_fields()
    chains = []
    if a.chains:
        raw = json.load(open(a.chains))
        chains = raw["chains"] if isinstance(raw, dict) else raw
    lines = []
    lines.append("Chain=" + ";".join(",".join(hex(x) if i == 0 else hex(x) for i, x in enumerate(c)) for c in chains[:16]))
    for key, fkey in (("Rpm", "rpm"), ("Speed", "speed"), ("Idle", "idle"), ("Redline", "redline"),
                      ("Gear", "gear"), ("Throttle", "throttle"), ("Brake", "brake"),
                      ("WheelSpeed0", "wheelspeed0"),
                      ("WheelSlip0", "wheelslip0")):
        if fkey in f:
            lines.append(f"{key}={f[fkey]}")
    if "wheelstride" in f:
        lines.append(f"WheelStride={f['wheelstride']}")
    text = open(ini, encoding="utf-8").read()
    for line in lines:
        key = line.split("=", 1)[0]
        out_lines = []
        found = False
        for ln in text.splitlines():
            if ln.strip().startswith(key + "="):
                out_lines.append(line)
                found = True
            else:
                out_lines.append(ln)
        if not found:
            out_lines.append(line)
        text = "\n".join(out_lines) + "\n"
    open(ini, "w", encoding="utf-8", newline="\n").write(text)
    print(f"updated {ini}:")
    for line in lines:
        print("  " + (line if len(line) < 100 else line[:97] + "..."))


def cmd_peek(a):
    ms.cmd_peek(a)


def main():
    p = argparse.ArgumentParser(description="NFS Heat telemetry detection helper (read-only)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info")
    g = sub.add_parser("gear", help="find the NFS Heat gear artifact")
    g.add_argument("--watch", action="store_true")
    g.add_argument("--interval", type=float, default=0.25)

    r = sub.add_parser("record", help="record memory around the gear artifact while driving")
    r.add_argument("addr", nargs="?", help="address to record around (default: gear artifact)")
    r.add_argument("--before", type=lambda x: int(x, 0), default=0x800)
    r.add_argument("--after", type=lambda x: int(x, 0), default=0x800)
    r.add_argument("--secs", type=float, default=40)
    r.add_argument("--interval", type=float, default=0.05)
    r.add_argument("--out")

    an = sub.add_parser("analyze", help="analyze a recorded window")
    an.add_argument("file", nargs="?", default=os.path.join(WORK, "window.npz"))
    an.add_argument("-n", type=int, default=60)
    an.add_argument("--ints", type=int, default=20)
    an.add_argument("--minrange", type=float, default=0.0001)

    w = sub.add_parser("watch", help="show live float values at addresses")
    w.add_argument("addrs", nargs="+")
    w.add_argument("--secs", type=float, default=20)
    w.add_argument("--interval", type=float, default=0.25)

    f = sub.add_parser("fields", help="save the chosen field addresses")
    f.add_argument("--rpm", required=True)
    f.add_argument("--speed", required=True)
    f.add_argument("--idle", required=True)
    f.add_argument("--redline", required=True)
    f.add_argument("--gear", required=True)
    f.add_argument("--throttle", required=True)
    f.add_argument("--brake")
    f.add_argument("--wheelspeed0")
    f.add_argument("--wheelslip0")
    f.add_argument("--stride", type=lambda x: int(x, 0), default=None)

    lv = sub.add_parser("live", help="print live telemetry through the saved chains")
    lv.add_argument("--chains")
    lv.add_argument("--secs", type=float, default=0)
    lv.add_argument("--hz", type=float, default=10)

    ap = sub.add_parser("apply", help="write chain and offsets into the plugin ini")
    ap.add_argument("--chains", required=True)
    ap.add_argument("--ini")

    pk = sub.add_parser("peek", help="read typed values at addresses")
    pk.add_argument("addrs", nargs="+")

    a = p.parse_args()
    {"info": cmd_info, "gear": cmd_gear, "record": cmd_record, "analyze": cmd_analyze,
     "watch": cmd_watch, "fields": cmd_fields, "live": cmd_live, "apply": cmd_apply,
     "peek": cmd_peek}[a.cmd](a)


if __name__ == "__main__":
    main()
