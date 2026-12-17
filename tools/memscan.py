#!/usr/bin/env python3
"""Read-only memory scanner for NeedForSpeedHeat.exe on Windows.

Uses OpenProcess + ReadProcessMemory (no writes, no debugger). Cheat-Engine
style workflow: start a scan, then narrow candidates with further filters.
State is kept in a session file so each command can run separately.

Adapted from kovapatrik's NFS 2015 memscan.py (which reads /proc/<pid>/mem
under Proton) for NFS Heat on native Windows.

Usage examples:
  memscan.py info
  memscan.py scan f32 --range 22.0 23.0          # new scan, value in range
  memscan.py next --range 30.5 31.5              # keep those now in range
  memscan.py next --changed | --unchanged | --inc | --dec
  memscan.py show [-n 40]                        # list candidates + current values
  memscan.py watch [-n 20] [--secs 10]           # sample candidates over time
  memscan.py dump ADDR [--len 0x200] [--type f32]# show memory around an address
  memscan.py diff ADDR [--len 0x400] [--secs 8]  # which nearby values change
  memscan.py ptrs ADDR [--back 0x2000]           # who points at/near ADDR
  memscan.py record --secs 45                    # speed hunt: still -> drive -> still
  memscan.py refine --secs 30                    # second drive, keep smooth curves
  memscan.py aob "00 00 .. AA 61 1C 3F"          # byte pattern search

Set MEMSCAN_PROC to scan another process (default NeedForSpeedHeat.exe).
"""
import argparse
import ctypes
import os
import struct
import sys
import time
from ctypes import wintypes as wt

import numpy as np

WORK = os.path.join(os.path.dirname(os.path.abspath(__file__)), "work")  # scratch output (git-ignored)
SESSION = os.environ.get("MEMSCAN_SESSION", os.path.join(WORK, "scan_session.npz"))
PROC_NAME = os.environ.get("MEMSCAN_PROC", "NeedForSpeedHeat.exe")
DTYPES = {"f32": np.float32, "f64": np.float64, "i32": np.int32, "u8": np.uint8, "i16": np.int16}
MAX_REGION = 1 << 30  # skip single mappings larger than 1 GiB

# ---------------------------------------------------------------- Win32 API
k32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
MEM_COMMIT = 0x1000
PAGE_GUARD = 0x100
PAGE_NOACCESS = 0x01
PAGE_READONLY = 0x02
PAGE_READWRITE = 0x04
PAGE_WRITECOPY = 0x08
PAGE_EXECUTE_READ = 0x20
PAGE_EXECUTE_READWRITE = 0x40
PAGE_EXECUTE_WRITECOPY = 0x80
READABLE = (PAGE_READONLY | PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READ |
            PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY)
WRITABLE = PAGE_READWRITE | PAGE_WRITECOPY | PAGE_EXECUTE_READWRITE | PAGE_EXECUTE_WRITECOPY
INVALID_HANDLE = ctypes.c_void_p(-1).value


class MEMORY_BASIC_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BaseAddress", ctypes.c_void_p),
        ("AllocationBase", ctypes.c_void_p),
        ("AllocationProtect", wt.DWORD),
        ("PartitionId", wt.WORD),
        ("RegionSize", ctypes.c_size_t),
        ("State", wt.DWORD),
        ("Protect", wt.DWORD),
        ("Type", wt.DWORD),
    ]


class PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_void_p),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", wt.LONG),
        ("dwFlags", wt.DWORD),
        ("szExeFile", ctypes.c_char * 260),
    ]


class MODULEENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("th32ModuleID", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("GlblcntUsage", wt.DWORD),
        ("ProccntUsage", wt.DWORD),
        ("modBaseAddr", ctypes.c_void_p),
        ("modBaseSize", wt.DWORD),
        ("hModule", ctypes.c_void_p),
        ("szModule", ctypes.c_char * 256),
        ("szExePath", ctypes.c_char * 260),
    ]


k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.OpenProcess.restype = wt.HANDLE
k32.CloseHandle.argtypes = [wt.HANDLE]
k32.CloseHandle.restype = wt.BOOL
k32.ReadProcessMemory.argtypes = [wt.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
k32.ReadProcessMemory.restype = wt.BOOL
k32.VirtualQueryEx.argtypes = [wt.HANDLE, ctypes.c_void_p,
                               ctypes.POINTER(MEMORY_BASIC_INFORMATION), ctypes.c_size_t]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.Process32First.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
k32.Process32First.restype = wt.BOOL
k32.Process32Next.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32)]
k32.Process32Next.restype = wt.BOOL
k32.Module32First.argtypes = [wt.HANDLE, ctypes.POINTER(MODULEENTRY32)]
k32.Module32First.restype = wt.BOOL
k32.Module32Next.argtypes = [wt.HANDLE, ctypes.POINTER(MODULEENTRY32)]
k32.Module32Next.restype = wt.BOOL


# ---------------------------------------------------------------- process
def find_pid(name=None):
    name = (name or PROC_NAME).lower()
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == INVALID_HANDLE:
        sys.exit(f"CreateToolhelp32Snapshot failed (error {ctypes.get_last_error()})")
    entry = PROCESSENTRY32()
    entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
    hits = []
    try:
        ok = k32.Process32First(snap, ctypes.byref(entry))
        while ok:
            exe = entry.szExeFile.decode(errors="replace").lower()
            if exe == name:
                hits.append(int(entry.th32ProcessID))
            ok = k32.Process32Next(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    if not hits:
        sys.exit(f"{PROC_NAME} is not running")
    return hits[0]


def module_info(pid, name=None):
    """Return (base, size) of the main module of the process."""
    name = (name or PROC_NAME).lower()
    snap = k32.CreateToolhelp32Snapshot(0x8 | 0x10, pid)  # TH32CS_SNAPMODULE | 32
    if not snap or snap == INVALID_HANDLE:
        sys.exit(f"CreateToolhelp32Snapshot(modules) failed (error {ctypes.get_last_error()})")
    entry = MODULEENTRY32()
    entry.dwSize = ctypes.sizeof(MODULEENTRY32)
    try:
        ok = k32.Module32First(snap, ctypes.byref(entry))
        while ok:
            if entry.szModule.decode(errors="replace").lower() == name:
                return int(entry.modBaseAddr or 0), int(entry.modBaseSize)
            ok = k32.Module32Next(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    sys.exit(f"module {name} not found in process {pid}")


def module_base(pid, name=None):
    return module_info(pid, name)[0]


def regions(pid, writable_only=True):
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        sys.exit(f"OpenProcess failed (error {ctypes.get_last_error()}); "
                 "run as administrator if the game is elevated")
    out = []
    addr = 0x10000
    mbi = MEMORY_BASIC_INFORMATION()
    try:
        while addr < 0x7FFFFFFFFFFF:
            got = k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi), ctypes.sizeof(mbi))
            if got != ctypes.sizeof(mbi):
                break
            base = int(mbi.BaseAddress or 0)
            size = int(mbi.RegionSize)
            if size <= 0:
                break
            prot = int(mbi.Protect)
            if (int(mbi.State) == MEM_COMMIT and (prot & READABLE) and
                    not (prot & PAGE_GUARD) and not (prot & PAGE_NOACCESS)):
                if (not writable_only or (prot & WRITABLE)) and size <= MAX_REGION:
                    out.append((base, base + size, prot, int(mbi.Type)))
            nxt = base + size
            if nxt <= addr:
                break
            addr = nxt
    finally:
        k32.CloseHandle(h)
    return out


class Mem:
    def __init__(self, pid):
        self.pid = pid
        self.h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
        if not self.h:
            sys.exit(f"OpenProcess failed (error {ctypes.get_last_error()}); "
                     "run as administrator if the game is elevated")

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def read(self, addr, size):
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
        if not ok:
            return None
        return buf.raw[:got.value]

    def read_array(self, addr, size, dtype):
        dt = np.dtype(dtype)
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = k32.ReadProcessMemory(self.h, ctypes.c_void_p(addr), buf, size, ctypes.byref(got))
        if not ok:
            return None
        n = got.value // dt.itemsize
        if n <= 0:
            return None
        return np.frombuffer(buf, dtype=dt, count=n)

    def read_pages(self, addrs):
        """Vectorised f32 read of many addresses: one read per distinct 4 KiB page."""
        addrs = np.asarray(addrs, dtype=np.uint64)
        pages, inv = np.unique(addrs >> np.uint64(12), return_inverse=True)
        offs = (addrs & np.uint64(0xFFF)).astype(np.int64) // 4
        out = np.full(len(addrs), np.nan, dtype=np.float32)
        page_vals = np.full((len(pages), 1024), np.nan, dtype=np.float32)
        for i, pg in enumerate(pages):
            buf = self.read(int(pg) << 12, 4096)
            if buf and len(buf) == 4096:
                page_vals[i] = np.frombuffer(buf, dtype=np.float32)
        out[:] = page_vals[inv, offs]
        return out

    def read_many(self, addrs, dtype):
        dt = np.dtype(dtype)
        size = dt.itemsize
        addrs = np.asarray(addrs, dtype=np.uint64)
        vals = np.full(len(addrs), np.nan if dt.kind == "f" else 0, dtype=dt)
        ok = np.zeros(len(addrs), dtype=bool)
        if len(addrs) == 0:
            return vals, ok
        pages = addrs >> 12
        order = np.argsort(pages, kind="stable")
        i = 0
        n = len(order)
        while i < n:
            pg = int(pages[order[i]])
            j = i + 1
            while j < n and int(pages[order[j]]) == pg:
                j += 1
            base = pg << 12
            buf = self.read(base, 4096)
            if buf:
                usable = len(buf) - len(buf) % size
                arr = np.frombuffer(buf[:usable], dtype=dt)
                for k in order[i:j]:
                    off = int(addrs[k]) - base
                    if off >= 0 and (off // size) < len(arr):
                        vals[k] = arr[off // size]
                        ok[k] = True
            i = j
        return vals, ok


def save(addrs, vals, dtype):
    os.makedirs(os.path.dirname(os.path.abspath(SESSION)), exist_ok=True)
    np.savez(SESSION, addrs=addrs, vals=vals, dtype=np.array(dtype))


def load():
    if not os.path.exists(SESSION):
        sys.exit("no scan session; run 'scan' first")
    d = np.load(SESSION)
    return d["addrs"], d["vals"], str(d["dtype"])


def label(base, addr):
    if base and base <= addr < base + 0x20000000:
        return f"{PROC_NAME}+{addr - base:#x}"
    return ""


# ---------------------------------------------------------------- commands
def cmd_info(a):
    pid = find_pid()
    base, size = module_info(pid)
    regs = regions(pid)
    total = sum(hi - lo for lo, hi, _, _ in regs)
    print(f"pid {pid}  {PROC_NAME} base {base:#x} size {size:#x}")
    print(f"{len(regs)} writable regions, {total / 2**20:.0f} MiB to scan")
    Mem(pid).close()
    print("memory readable: yes")


def cmd_scan(a):
    pid = find_pid()
    mem = Mem(pid)
    dtype = DTYPES[a.type]
    lo_v, hi_v = a.range
    align = np.dtype(dtype).itemsize if a.type != "u8" else 1
    all_addrs, all_vals = [], []
    t0 = time.time()
    scanned = 0
    for lo, hi, _, _ in regions(pid, writable_only=not a.readable):
        CH = 32 << 20
        for start in range(lo, hi, CH):
            arr = mem.read_array(start, min(CH, hi - start), dtype)
            if arr is None or len(arr) == 0:
                continue
            scanned += len(arr) * align
            with np.errstate(invalid="ignore"):
                m = (arr >= lo_v) & (arr <= hi_v)
                if a.nonzero:
                    m &= arr != 0
            idx = np.nonzero(m)[0]
            if len(idx):
                all_addrs.append(start + idx.astype(np.uint64) * align)
                all_vals.append(np.asarray(arr[idx], dtype=dtype))
    addrs = np.concatenate(all_addrs) if all_addrs else np.zeros(0, np.uint64)
    vals = np.concatenate(all_vals) if all_vals else np.zeros(0, dtype)
    save(addrs, vals, a.type)
    mem.close()
    print(f"scanned {scanned / 2**20:.0f} MiB in {time.time() - t0:.1f}s -> {len(addrs)} candidates")


def cmd_next(a):
    addrs, old, tname = load()
    pid = find_pid()
    mem = Mem(pid)
    dtype = DTYPES[tname]
    cur, ok = mem.read_many(addrs, dtype)
    mem.close()
    keep = ok.copy()
    with np.errstate(invalid="ignore"):
        if a.range:
            keep &= (cur >= a.range[0]) & (cur <= a.range[1])
        if a.changed:
            keep &= cur != old
        if a.unchanged:
            keep &= cur == old
        if a.inc:
            keep &= cur > old
        if a.dec:
            keep &= cur < old
    save(addrs[keep], cur[keep], tname)
    print(f"{len(addrs)} -> {int(keep.sum())} candidates")
    if keep.sum() <= 30:
        cmd_show(argparse.Namespace(n=30))


def cmd_show(a):
    addrs, old, tname = load()
    pid = find_pid()
    base = module_base(pid)
    mem = Mem(pid)
    cur, ok = mem.read_many(addrs, DTYPES[tname])
    mem.close()
    print(f"{len(addrs)} candidates ({tname})")
    for i in range(min(a.n, len(addrs))):
        print(f"  {int(addrs[i]):#014x}  last={old[i]!s:>12}  now={cur[i]!s:>12}  {label(base, int(addrs[i]))}")


def cmd_watch(a):
    addrs, _, tname = load()
    addrs = addrs[: a.n]
    mem = Mem(find_pid())
    t_end = time.time() + a.secs
    rows = []
    try:
        while time.time() < t_end:
            cur, _ = mem.read_many(addrs, DTYPES[tname])
            rows.append(cur)
            time.sleep(a.interval)
    finally:
        mem.close()
    rows = np.array(rows)
    for i, ad in enumerate(addrs):
        col = rows[:, i]
        print(f"  {int(ad):#014x}  min={np.nanmin(col):10.3f} max={np.nanmax(col):10.3f}  "
              + " ".join(f"{v:.1f}" for v in col[:: max(1, len(col) // 12)]))


def cmd_dump(a):
    pid = find_pid()
    mem = Mem(pid)
    addr = int(a.addr, 0)
    start = addr - a.len // 2 if a.center else addr
    buf = mem.read(start, a.len)
    mem.close()
    if not buf:
        sys.exit("unreadable")
    if a.type == "f32":
        for off in range(0, len(buf) - 3, 4):
            f = struct.unpack_from("<f", buf, off)[0]
            i = struct.unpack_from("<i", buf, off)[0]
            q = struct.unpack_from("<Q", buf, off)[0] if off % 8 == 0 and off + 8 <= len(buf) else None
            mark = "  <== target" if start + off == addr else ""
            qs = f" q={q:#x}" if q and 0x10000 < q < 0x7fffffffffff else ""
            print(f"  {start + off - addr:+#07x} {start + off:#014x}  f={f:14.4f}  i={i:12d}{qs}{mark}")
    else:
        for off in range(0, len(buf), 16):
            chunk = buf[off:off + 16]
            hexs = " ".join(f"{b:02x}" for b in chunk)
            asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
            print(f"  {start + off - addr:+#07x} {start + off:#014x}  {hexs:<48} {asc}")


def cmd_diff(a):
    """Sample a window around ADDR repeatedly; print offsets whose value changes."""
    mem = Mem(find_pid())
    addr = int(a.addr, 0)
    start = addr - a.len // 2
    samples = []
    t_end = time.time() + a.secs
    try:
        while time.time() < t_end:
            buf = mem.read(start, a.len)
            if buf and len(buf) == a.len:
                samples.append(np.frombuffer(buf, dtype=np.float32).copy())
            time.sleep(a.interval)
    finally:
        mem.close()
    if not samples:
        sys.exit("could not read the window")
    s = np.array(samples)
    if a.save:
        np.savez(a.save, start=start, addr=addr, samples=s, interval=a.interval)
        print(f"saved {len(s)} samples of {a.len:#x} bytes to {a.save}")
        if a.quiet:
            return
    with np.errstate(invalid="ignore"):
        rng = np.nanmax(s, 0) - np.nanmin(s, 0)
    ref = s[:, (addr - start) // 4]
    for k in np.nonzero(rng > 0)[0]:
        col = s[:, k]
        if not np.all(np.isfinite(col)) or np.nanmax(np.abs(col)) > 1e7:
            continue
        with np.errstate(invalid="ignore", divide="ignore"):
            c = np.corrcoef(col, ref)[0, 1] if np.std(ref) > 0 and np.std(col) > 0 else float("nan")
        off = start + 4 * k - addr
        print(f"  {off:+#07x}  min={col.min():12.3f} max={col.max():12.3f}  corr_w_target={c:+.2f}  "
              + " ".join(f"{v:.1f}" for v in col[:: max(1, len(col) // 10)]))


def cmd_ptrs(a):
    """Find 8-byte values pointing into [ADDR-back, ADDR]."""
    pid = find_pid()
    mem = Mem(pid)
    base = module_base(pid)
    addr = int(a.addr, 0)
    lo_t, hi_t = addr - a.back, addr
    hits = []
    for lo, hi, _, _ in regions(pid):
        CH = 32 << 20
        for start in range(lo, hi, CH):
            arr = mem.read_array(start, min(CH, hi - start), np.uint64)
            if arr is None or len(arr) == 0:
                continue
            idx = np.nonzero((arr >= lo_t) & (arr <= hi_t))[0]
            for k in idx:
                hits.append((start + 8 * int(k), int(arr[k])))
    mem.close()
    hits.sort(key=lambda h: (0 if label(base, h[0]) else 1, h[1]))
    print(f"{len(hits)} pointers into [{lo_t:#x}, {hi_t:#x}]")
    for where, val in hits[: a.n]:
        print(f"  at {where:#014x} {label(base, where):24} -> {val:#014x} (target{val - addr:+#x})")


def cmd_record(a):
    """Speed hunt without pausing: ~0 at start, rises above --peak, ~0 again at the end.

    Repeated full passes over writable memory for --secs seconds. Per 4-byte slot it
    keeps: still-a-candidate flag and the max value seen. Only chunks with surviving
    candidates are re-read.
    """
    pid = find_pid()
    mem = Mem(pid)
    CH = 16 << 20
    chunks = []
    for lo, hi, _, _ in regions(pid):
        for start in range(lo, hi, CH):
            chunks.append([start, min(CH, hi - start), None, None])
    still, lo_ok, hi_ok = a.still, -a.still - 1.0, a.max

    def read_arr(c):
        arr = mem.read_array(c[0], c[1], np.float32)
        if arr is None or len(arr) < 1:
            return None
        return arr

    t0 = time.time()
    # pass 0: standing still
    for c in chunks:
        arr = read_arr(c)
        if arr is None:
            continue
        with np.errstate(invalid="ignore"):
            m = np.abs(arr) <= still
        if m.any():
            c[2], c[3] = m, arr.copy()
    chunks = [c for c in chunks if c[2] is not None]
    n0 = sum(int(c[2].sum()) for c in chunks)
    print(f"[{time.time() - t0:5.1f}s] pass 0 (still): {n0} candidates", flush=True)

    passes = 0
    t_end = t0 + a.secs
    last_print = 0.0
    while time.time() < t_end - 1:
        passes += 1
        t_pass = time.time()
        for c in chunks:
            arr = read_arr(c)
            if arr is None or len(arr) != len(c[2]):
                c[2][:] = False
                continue
            with np.errstate(invalid="ignore"):
                c[2] &= (arr >= lo_ok) & (arr <= hi_ok)
                np.maximum(c[3], arr, out=c[3], where=c[2])
        chunks = [c for c in chunks if c[2].any()]
        n = sum(int(c[2].sum()) for c in chunks)
        peaked = sum(int((c[2] & (c[3] >= a.peak)).sum()) for c in chunks)
        if time.time() - last_print >= 5:
            last_print = time.time()
            print(f"[{time.time() - t0:5.1f}s] pass {passes}: {n} in range, {peaked} have peaked >= {a.peak}", flush=True)
        time.sleep(max(0.0, a.interval - (time.time() - t_pass)))
    while time.time() < t_end:
        time.sleep(0.1)
    # final pass: standing still again
    addrs, maxes = [], []
    for c in chunks:
        arr = read_arr(c)
        if arr is None or len(arr) != len(c[2]):
            continue
        with np.errstate(invalid="ignore"):
            m = c[2] & (np.abs(arr) <= still) & (c[3] >= a.peak)
        idx = np.nonzero(m)[0]
        if len(idx):
            addrs.append(c[0] + idx.astype(np.uint64) * 4)
            maxes.append(c[3][idx])
    addrs = np.concatenate(addrs) if addrs else np.zeros(0, np.uint64)
    maxes = np.concatenate(maxes) if maxes else np.zeros(0, np.float32)
    save(addrs, maxes, "f32")
    mem.close()
    print(f"[{time.time() - t0:5.1f}s] final (still again): {len(addrs)} candidates; session saved "
          f"('last' column = max seen)")
    base = module_base(pid)
    order = np.argsort(-maxes)
    hist = {}
    for mx in maxes:
        key = "m/s-like (15-40)" if mx < 40 else ("mph-like (40-75)" if mx < 75 else "km/h-like (75+)")
        hist[key] = hist.get(key, 0) + 1
    print("max-value buckets:", hist)
    for i in order[: a.n]:
        print(f"  {int(addrs[i]):#014x}  max={maxes[i]:9.3f}  {label(base, int(addrs[i]))}")


SERIES = os.path.join(os.path.dirname(SESSION), "refine_series.npz")


def show_curves(addrs, s, times, n):
    if len(addrs) == 0:
        return
    peaks = np.nanmax(s, 0)
    norm = s / np.maximum(peaks, 1e-6)
    order = np.argsort(-peaks)
    step = max(1, len(times) // 16)
    print(f"  {'address':14}  {'peak':>8}  {'peak/3.6':>8}  curve (every {times[step] - times[0]:.1f}s, as % of peak)")
    for i in order[:n]:
        curve = " ".join(f"{int(v * 100):3d}" for v in norm[::step, i])
        print(f"  {int(addrs[i]):#014x}  {peaks[i]:8.2f}  {peaks[i] / 3.6:8.2f}  {curve}")


def cmd_refine(a):
    """Second drive over the saved candidates, sampling each one's curve over time."""
    addrs, _, _ = load()
    mem = Mem(find_pid())
    t0 = time.time()
    times, rows = [], []
    last_print = 0
    try:
        while time.time() - t0 < a.secs:
            t = time.time()
            rows.append(mem.read_pages(addrs))
            times.append(t - t0)
            if t - last_print >= 5:
                last_print = t
                print(f"[{t - t0:5.1f}s] sampling {len(addrs)} candidates", flush=True)
            time.sleep(max(0.0, a.interval - (time.time() - t)))
    finally:
        mem.close()
    s = np.array(rows)
    times = np.array(times)
    np.savez(SERIES, addrs=addrs, series=s, times=times)
    with np.errstate(invalid="ignore", divide="ignore"):
        peak = np.nanmax(s, 0)
        jump = np.nanmax(np.abs(np.diff(s, axis=0)), 0) / np.maximum(peak, 1e-6)
        checks = [
            ("readable the whole time", np.all(np.isfinite(s), 0)),
            (f"~0 at the start (|v|<={a.still})", np.abs(s[0]) <= a.still),
            (f"~0 at the end (|v|<={a.still})", np.abs(s[-1]) <= a.still),
            (f"reached >= {a.peak}", peak >= a.peak),
            (f"never below {-a.still - 1}", np.nanmin(s, 0) >= -a.still - 1),
            (f"never above {a.max}", peak <= a.max),
            # speed moves smoothly: reject values that jump a lot between samples
            (f"smooth (jump <= {a.maxjump:.0%} of peak)", jump <= a.maxjump),
        ]
    ok = np.ones(len(addrs), dtype=bool)
    print(f"[{time.time() - t0:5.1f}s] {len(addrs)} candidates checked:")
    for name, m in checks:
        before = int(ok.sum())
        ok &= m
        print(f"    {name:38} alone passes {int(m.sum()):7d}   cumulative {before:7d} -> {int(ok.sum()):7d}")
    keep = np.nonzero(ok)[0]
    if len(keep) == 0:
        print("No candidate passed every check; session left unchanged so you can retry.")
        return
    save(addrs[keep], s[-1, keep], "f32")
    print(f"{len(addrs)} -> {len(keep)} candidates (session updated, curves in {SERIES})")
    show_curves(addrs[keep], s[:, keep], times, a.n)


def parse_pattern(text):
    """'00 00 .. AA 61' -> list of int or None (wildcard)."""
    parts = text.replace("?", "..").split()
    if len(parts) == 1 and len(parts[0]) > 2:
        parts = [parts[0][i:i + 2] for i in range(0, len(parts[0]), 2)]
    pat = []
    for p in parts:
        if p in ("..", "??", "**"):
            pat.append(None)
        else:
            pat.append(int(p, 16))
    return pat


def match_pattern(arr, pat):
    """Return np array of indices in uint8 array `arr` where pat matches."""
    if not pat:
        return np.zeros(0, dtype=np.int64)
    # anchor on a non-zero byte: arrays full of zeros would keep millions of
    # candidates alive for every 0x00 byte of the pattern
    first = next((i for i, b in enumerate(pat) if b not in (None, 0)), None)
    if first is None:
        first = next((i for i, b in enumerate(pat) if b is not None), None)
    if first is None:
        return np.arange(0, max(0, len(arr) - len(pat) + 1), dtype=np.int64)
    idx = np.nonzero(arr[: len(arr) - len(pat) + 1 + first] == pat[first])[0] - first
    idx = idx[(idx >= 0) & (idx <= len(arr) - len(pat))]
    for k, b in enumerate(pat):
        if b is None or k == first:
            continue
        idx = idx[arr[idx + k] == b]
        if len(idx) == 0:
            break
    return idx


def cmd_aob(a):
    pid = find_pid()
    mem = Mem(pid)
    pat = parse_pattern(a.pattern)
    print(f"pattern: {' '.join('..' if b is None else f'{b:02X}' for b in pat)}  ({len(pat)} bytes)")
    hits = []
    t0 = time.time()
    for lo, hi, _, _ in regions(pid, writable_only=True):
        CH = 32 << 20
        for start in range(lo, hi, CH):
            size = min(CH, hi - start)
            buf = mem.read(start, size)
            if not buf:
                continue
            arr = np.frombuffer(buf, dtype=np.uint8)
            idx = match_pattern(arr, pat)
            for k in idx:
                if a.max == 0 or len(hits) < a.max:
                    hits.append(start + int(k))
    mem.close()
    print(f"{len(hits)} matches in {time.time() - t0:.1f}s")
    base = module_base(pid)
    for h in hits[: a.n]:
        print(f"  {h:#014x}  {label(base, h)}")


def cmd_peek(a):
    """Read typed values at ADDR (e.g. after finding a candidate) or a small window."""
    pid = find_pid()
    mem = Mem(pid)
    base = module_base(pid)
    for text in a.addrs:
        addr = int(text, 0)
        buf = mem.read(addr, 4)
        if not buf or len(buf) < 4:
            print(f"  {addr:#014x} unreadable")
            continue
        f = struct.unpack("<f", buf)[0]
        i = struct.unpack("<i", buf)[0]
        u = struct.unpack("<I", buf)[0]
        print(f"  {addr:#014x}  f={f:14.4f}  i={i:12d}  u={u:#010x}  {label(base, addr)}")
    mem.close()


def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("info")
    s = sub.add_parser("scan")
    s.add_argument("type", choices=DTYPES)
    s.add_argument("--range", nargs=2, type=float, required=True)
    s.add_argument("--nonzero", action="store_true")
    s.add_argument("--readable", action="store_true", help="include read-only regions")
    n = sub.add_parser("next")
    n.add_argument("--range", nargs=2, type=float)
    for flag in ("changed", "unchanged", "inc", "dec"):
        n.add_argument(f"--{flag}", action="store_true")
    sh = sub.add_parser("show")
    sh.add_argument("-n", type=int, default=40)
    w = sub.add_parser("watch")
    w.add_argument("-n", type=int, default=20)
    w.add_argument("--secs", type=float, default=10)
    w.add_argument("--interval", type=float, default=0.25)
    d = sub.add_parser("dump")
    d.add_argument("addr")
    d.add_argument("--len", type=lambda x: int(x, 0), default=0x100)
    d.add_argument("--type", choices=["f32", "hex"], default="f32")
    d.add_argument("--center", action="store_true")
    df = sub.add_parser("diff")
    df.add_argument("addr")
    df.add_argument("--len", type=lambda x: int(x, 0), default=0x400)
    df.add_argument("--secs", type=float, default=8)
    df.add_argument("--interval", type=float, default=0.1)
    df.add_argument("--save", help="also save every sample to this .npz file")
    df.add_argument("--quiet", action="store_true", help="with --save: don't print the table")
    pt = sub.add_parser("ptrs")
    pt.add_argument("addr")
    pt.add_argument("--back", type=lambda x: int(x, 0), default=0x2000)
    pt.add_argument("-n", type=int, default=40)
    r = sub.add_parser("record")
    r.add_argument("--secs", type=float, default=60)
    r.add_argument("--still", type=float, default=0.5, help="|value| counted as standing still")
    r.add_argument("--peak", type=float, default=15, help="value must reach at least this")
    r.add_argument("--max", type=float, default=450, help="value must never exceed this")
    r.add_argument("--interval", type=float, default=0.5, help="minimum seconds per pass")
    r.add_argument("-n", type=int, default=40)
    rf = sub.add_parser("refine")
    rf.add_argument("--secs", type=float, default=60)
    rf.add_argument("--interval", type=float, default=0.1)
    rf.add_argument("--still", type=float, default=0.5)
    rf.add_argument("--peak", type=float, default=15)
    rf.add_argument("--max", type=float, default=450)
    rf.add_argument("--maxjump", type=float, default=0.35, help="max change between samples, as fraction of peak")
    rf.add_argument("-n", type=int, default=40)
    ao = sub.add_parser("aob")
    ao.add_argument("pattern", help="hex bytes, '..' = wildcard, e.g. '00 00 .. AA 61'")
    ao.add_argument("--max", type=int, default=0, help="stop after this many matches (0 = all)")
    ao.add_argument("-n", type=int, default=40)
    pk = sub.add_parser("peek")
    pk.add_argument("addrs", nargs="+")
    a = p.parse_args()
    {"info": cmd_info, "scan": cmd_scan, "next": cmd_next, "show": cmd_show, "watch": cmd_watch,
     "dump": cmd_dump, "diff": cmd_diff, "ptrs": cmd_ptrs, "record": cmd_record,
     "refine": cmd_refine, "aob": cmd_aob, "peek": cmd_peek}[a.cmd](a)


if __name__ == "__main__":
    main()
