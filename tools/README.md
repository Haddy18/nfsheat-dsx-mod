# NFS Heat telemetry detection tools

Read-only Python 3 tools (need `numpy`) that attach to the running
`NeedForSpeedHeat.exe` with `OpenProcess` + `ReadProcessMemory`. Nothing is
written to the game.

Adapted from kovapatrik's NFS 2015 tools (Linux/Proton `/proc/<pid>/mem`) to
Windows.

## Files

- `memscan.py` - Cheat-Engine style scanner:
  `info`, `scan`, `next`, `show`, `watch`, `dump`, `diff`, `ptrs`, `record`,
  `refine`, `aob`, `peek`.
- `ptrscan.py` - pointer-chain scanner:
  `scan ADDR` walks back from an address to fixed offsets in the module;
  `check FILE --sig gear|block` resolves saved chains in a new game session.
- `probe.py` - guided NFS Heat workflow:
  `gear`, `record`, `analyze`, `watch`, `fields`, `live`, `apply`, `peek`.

Scratch output goes to `tools/work/` (git-ignored): `gear.json`,
`window.npz`, `fields.json`, `chains.json`, `chains-keep.json`.

## Quick start

With the game running and the car in free roam/free driving:

```bash
python tools/probe.py info
python tools/probe.py gear --watch         # Ctrl+C to stop watching
python tools/probe.py record --secs 40     # drive and shift while it records
python tools/probe.py analyze              # candidates by offset from the gear artifact
```

Then pick the fields (addresses from `analyze`), save them and look for pointer
chains:

```bash
python tools/probe.py fields --rpm ADDR --speed ADDR --idle ADDR --redline ADDR --gear ADDR --throttle ADDR
python tools/ptrscan.py scan RPM_ADDR --out tools/work/chains.json
# restart the game, drive, then:
python tools/ptrscan.py check tools/work/chains.json --sig block --keep tools/work/chains-keep.json
python tools/probe.py live
python tools/probe.py apply --chains tools/work/chains-keep.json --ini ../NFSHeatDualSenseTriggers.ini
```

See `../docs/nfs-heat-detection.md` for the full explanation, the known NFS
Heat anchors and the generic scanner commands.

## Notes

- If the game runs elevated, run the terminal as administrator too
  (`OpenProcess` needs read access).
- `MEMSCAN_PROC` overrides the process name (default `NeedForSpeedHeat.exe`).
- `memscan.py` session file: `tools/work/scan_session.npz`; override with
  `MEMSCAN_SESSION`.
