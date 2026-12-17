#!/usr/bin/env python3
"""Pointer-chain scanner (Cheat-Engine style) for NeedForSpeedHeat.exe on Windows.

  ptrscan.py scan ADDR [--depth 5] [--off0 0x2000] [--off 0x800] [--out work/chains.json]
      Snapshot all pointers in writable memory, then walk backwards from ADDR
      until chains start at a fixed location inside NeedForSpeedHeat.exe.
  ptrscan.py check CHAINS.json [--sig gear|block] [--keep OUT.json]
      Resolve every saved chain in the *current* game session and report which
      ones still land on a plausible value (use after a game restart).

A chain is: [module_offset, off1, off2, ..., offN]
  p = read_u64(base + module_offset); p = read_u64(p + off1); ... ; target = p + offN

Adapted from kovapatrik's NFS 2015 ptrscan.py (Linux/Proton) for native Windows.
"""
import argparse
import json
import os
import struct
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import memscan as ms  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))

# NFS Heat gear anchor: 12 zero bytes then 0.6104f twice (found by the
# H-Shifter mod, x0reaxeax/nfsheat-hshifter). The current gear value (u32,
# 0 = R, 1 = N, 2 = 1st, ...) sits at artifact + 0x14.
GEAR_PATTERN = bytes.fromhex("00" * 12 + "AA611C3F" + "AA611C3F")
GEAR_ARTIFACT_OFFSET = 0x14


def snapshot(pid, mem):
    """Return (where, value) arrays of every 8-byte-aligned value that points into a writable region."""
    regs = ms.regions(pid)
    starts = np.array([r[0] for r in regs], dtype=np.uint64)
    ends = np.array([r[1] for r in regs], dtype=np.uint64)
    order = np.argsort(starts)
    starts, ends = starts[order], ends[order]
    lo_all, hi_all = int(starts[0]), int(ends[-1])
    W, V = [], []
    total = 0
    t0 = time.time()
    for lo, hi, _, _ in regs:
        CH = 32 << 20
        for st in range(lo, hi, CH):
            arr = mem.read_array(st, min(CH, hi - st), np.uint64)
            if arr is None or len(arr) == 0:
                continue
            total += len(arr) * 8
            m = (arr >= lo_all) & (arr < hi_all) & ((arr & np.uint64(7)) == 0)
            idx = np.nonzero(m)[0]
            if not len(idx):
                continue
            vals = arr[idx]
            # keep only values that fall inside some writable region
            k = np.searchsorted(starts, vals, side="right") - 1
            ok = (k >= 0) & (vals < ends[np.clip(k, 0, None)])
            W.append(st + idx[ok].astype(np.uint64) * np.uint64(8))
            V.append(vals[ok])
    where = np.concatenate(W) if W else np.zeros(0, np.uint64)
    val = np.concatenate(V) if V else np.zeros(0, np.uint64)
    o = np.argsort(val, kind="stable")
    print(f"snapshot: {total / 2**20:.0f} MiB, {len(val)} pointers, {time.time() - t0:.1f}s", flush=True)
    return where[o], val[o]


def cmd_scan(a):
    pid = ms.find_pid()
    mem = ms.Mem(pid)
    mlo, msize = ms.module_info(pid)
    mhi = mlo + msize
    print(f"{ms.PROC_NAME} image {mlo:#x}-{mhi:#x}")
    where, val = snapshot(pid, mem)
    mem.close()
    target = int(a.addr, 0)

    # node: address we want to reach; path to target as list of offsets (outermost first)
    level = {target: []}
    chains = []
    seen = {target}
    for depth in range(a.depth):
        maxoff = a.off0 if depth == 0 else a.off
        nxt = {}
        tgt = np.array(sorted(level), dtype=np.uint64)
        lo_i = np.searchsorted(val, tgt - np.uint64(maxoff), side="left")
        hi_i = np.searchsorted(val, tgt, side="right")
        for t, i0, i1 in zip(tgt.tolist(), lo_i.tolist(), hi_i.tolist()):
            if i1 - i0 > a.fanout:  # very popular target (allocator lists etc.): take the closest ones
                i0 = i1 - a.fanout
            for j in range(i0, i1):
                w = int(where[j])
                off = t - int(val[j])
                path = [off] + level[t]
                if mlo <= w < mhi:
                    chains.append([w - mlo] + path)
                elif w not in seen and len(nxt) < a.maxnodes:
                    seen.add(w)
                    nxt[w] = path
        print(f"depth {depth + 1}: {len(nxt)} new nodes, {len(chains)} chains so far", flush=True)
        if not nxt or len(chains) >= a.maxchains:
            break
        level = nxt
    # prefer short chains with small offsets
    chains.sort(key=lambda c: (len(c), sum(c[1:])))
    out = a.out or os.path.join(ms.WORK, "chains.json")
    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    json.dump({"target": target, "chains": chains}, open(out, "w"))
    print(f"{len(chains)} chains saved to {out}")
    for c in chains[:15]:
        print("  " + ms.PROC_NAME + "+" + hex(c[0]) + " -> " + " -> ".join(hex(o) for o in c[1:]))


def resolve(mem, base, chain):
    p = base + chain[0]
    for off in chain[1:]:
        b = mem.read(p, 8)
        if not b or len(b) < 8:
            return None
        p = struct.unpack("<Q", b)[0]
        if p < 0x10000 or p > 0x7FFFFFFFFFFF:
            return None
        p += off
    return p


def looks_like_gear(mem, addr):
    """Check that addr - 0x14 is the gear artifact and addr holds a valid gear."""
    b = mem.read(addr - GEAR_ARTIFACT_OFFSET, 0x18)
    if not b or len(b) < 0x18:
        return False, {}
    if b[:len(GEAR_PATTERN)] != GEAR_PATTERN:
        return False, {}
    gear = struct.unpack_from("<I", b, 0x14)[0]
    ok = 1 <= gear <= 9
    return ok, {"gear": gear}


def cmd_check(a):
    data = json.load(open(a.file))
    chains = data["chains"]
    pid = ms.find_pid()
    mem = ms.Mem(pid)
    base, _ = ms.module_info(pid)
    keep = []
    for i, c in enumerate(chains):
        t = resolve(mem, base, c)
        if t is None:
            continue
        if a.sig == "gear":
            ok, info = looks_like_gear(mem, t)
        else:
            ok, info = looks_like_block(mem, t)
        if ok:
            keep.append((c, t, info))
    mem.close()
    print(f"{len(chains)} chains -> {len(keep)} resolved")
    for c, t, info in keep[: a.n]:
        print("  " + ms.PROC_NAME + "+" + hex(c[0]) + " -> " + " -> ".join(hex(o) for o in c[1:])
              + f"  => {t:#x}  {info}")
    if a.keep and keep:
        json.dump({"chains": [c for c, _, _ in keep]}, open(a.keep, "w"))
        print(f"kept {len(keep)} chains in {a.keep}")


def looks_like_block(mem, addr):
    """Telemetry block check using the offsets saved by tools/probe.py.

    The offsets come from tools/work/fields.json (written by probe.py apply):
    {rpm, speed, idle, redline, gear, throttle}
    """
    f = os.path.join(ms.WORK, "fields.json")
    if not os.path.exists(f):
        sys.exit("no tools/work/fields.json; run tools/probe.py apply first or use --sig gear")
    offs = json.load(open(f))

    def rd(off, dtype="f"):
        fmt = "<I" if dtype == "u" else "<f"
        b = mem.read(addr + off, 4)
        if not b or len(b) < 4:
            return None
        return struct.unpack(fmt, b)[0]

    rpm = rd(offs["rpm"])
    speed = rd(offs["speed"])
    idle = rd(offs["idle"])
    redline = rd(offs["redline"])
    gear = rd(offs["gear"], "u")
    throttle = rd(offs["throttle"])
    if None in (rpm, speed, idle, redline, gear, throttle):
        return False, {}
    ok = (300 < idle < 3000 and 2000 < redline < 20000 and gear <= 10 and
          0 < rpm < redline * 1.3 and 0 <= abs(speed) < 150 and -0.1 <= throttle <= 1.1)
    return ok, dict(rpm=rpm, speed=speed, gear=gear, throttle=throttle, idle=idle, redline=redline)


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan")
    s.add_argument("addr")
    s.add_argument("--depth", type=int, default=5)
    s.add_argument("--off0", type=lambda x: int(x, 0), default=0x2000, help="max offset into the target object")
    s.add_argument("--off", type=lambda x: int(x, 0), default=0x800, help="max offset at higher levels")
    s.add_argument("--fanout", type=int, default=64)
    s.add_argument("--maxnodes", type=int, default=300000)
    s.add_argument("--maxchains", type=int, default=200000)
    s.add_argument("--out")
    c = sub.add_parser("check")
    c.add_argument("file")
    c.add_argument("--keep")
    c.add_argument("--sig", choices=["gear", "block"], default="gear")
    c.add_argument("-n", type=int, default=20)
    a = p.parse_args()
    {"scan": cmd_scan, "check": cmd_check}[a.cmd](a)


if __name__ == "__main__":
    main()
