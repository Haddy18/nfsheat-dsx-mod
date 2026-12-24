# NFS Heat: what changes from NFS 2015 and how the telemetry map is found

NFS 2015 (`NFS16.exe`) and NFS Heat (`NeedForSpeedHeat.exe`) both load at
`0x140000000` with no ASLR and both run on Frostbite, but the car data layout is
different. The NFS 2015 offsets (`kChains` and the block relative to the engine
RPM pointer) do not apply to NFS Heat.

This document lists what is already known about NFS Heat, the final map in the
plugin and the steps used to find it with the tools in `tools/`.

## Final map (in `NFSHeatDualSenseTriggers.ini`)

The base `E` is the engine RPM address, like in NFS 2015. The fields at fixed
offsets from `E` are:

| Field | Offset from `E` | Unit |
|---|---|---|
| `Rpm` | `0` | RPM (f32) |
| `Idle` | `-16` (`-0x10`) | RPM at idle (f32) |
| `Redline` | `-12` (`-0x0C`) | redline RPM (f32) |
| `Speed` | `-236` (`-0xEC`) | m/s (f32) |
| `WheelSpeed0` | `-120` (`-0x78`) | rad/s (f32), 4 floats, stride 4 |
| `Throttle` | `16` (`+0x10`) | 0..1 (f32) |
| `Gear` | `80` (`+0x50`) | raw u32 (`0` = R, `1` = N, `2` = 1st, ...) |
| `Brake` | not mapped (`0`) | 0..1 (f32), optional: wheel lock needs the brake pedal |

NFS Heat has no slip ratio field (`WheelSlip0=0`). The plugin derives it as
`(wheel[i] * 0.36 - speed) / max(|speed|, 1.0)`, with a wheel radius of 0.36 m.
`Chain` holds the 16 pointer chains that resolved in a new game session; the
first one that resolves wins.

## Known NFS Heat anchors

These come from public NFS Heat research (checked December 2026). Verify them
at runtime before relying on them.

- **Gear artifact** (used by
  [x0reaxeax/nfsheat-hshifter](https://github.com/x0reaxeax/nfsheat-hshifter)):
  a byte pattern found in writable memory:

  ```
  00 00 00 00 00 00 00 00 00 00 00 00 AA 61 1C 3F AA 61 1C 3F
  ```

  The match address ends in `0x4`. The current gear is a `u32` at
  `artifact + 0x14`: `0 = R`, `1 = N`, `2 = 1st`, ... `9 = 8th`.
  `tools/probe.py gear` uses this pattern and the same checks as the H-Shifter
  mod (valid gear value, live memory at `+0x30`, static at `+0x28`).

- **Cheat Engine table** (atul1503/Cheat-Engine-Tables, `NeedForSpeedHeat.CT`),
  code offsets are version-specific and the installed exe is packed, so treat
  these as hints only:
  - RPM read at `NeedForSpeedHeat.exe+0xBEA53B5`: `mov eax, [rbx+0xA68]`
  - gear write at `NeedForSpeedHeat.exe+0xC10917B`: `mov [rdi+0x130], ebx`
  - speedometer read at `NeedForSpeedHeat.exe+0xB8D587D`: `movss xmm0, [rdi+0xCC]`
  - speed vector at `+0xB5F4B4C`; steering at `+0xB5FF2FE`
  - car handling block at `+0xB604604`; nitrous at `[rdi+0x40C]`

  The exe on disk is packed/encrypted (entropy ~8 in `.code`, `.text1` and
  `.sbss`), so static analysis of the file is not useful. All scans must be done
  on the running process.

- **NFS 2015 comparison** (`docs/memory-map.md` in kovapatrik's
  nfs2015-dualsense): 6 pointer chains from module static data to the engine
  block, block base `E =` engine RPM address, fields at fixed offsets
  (`speed = E+0x80`, `gear = E-0x1C`, `throttle = E-0x14`, idle/redline at
  `E-0x80`/`E-0x78`, four wheel speeds at `E+0x11C + 0x18*i`, slip at
  `E+0x120 + 0x18*i`). The plugin's sanity check uses these ranges.

## What the plugin needs

`NFSHeatDualSenseTriggers.ini` (`[Telemetry]`):

| Key | Meaning |
|---|---|
| `Chain` | one or more pointer chains, `module_offset,off1,...,final_offset`, separated by `;` |
| `Rpm` | offset to engine RPM (f32) from the resolved base |
| `Speed` | offset to speed in m/s (f32) |
| `Idle` / `Redline` | car constants (f32, whole numbers) |
| `Gear` | gear (u32: 0=R, 1=N, 2=1st, ... 9=8th) |
| `Throttle` | throttle 0..1 (f32) |
| `Brake` | optional: brake pedal 0..1 (f32); `0` = not mapped and the wheel-lock effect stays off, like NFS Unbound without the brake pedal |
| `WheelSpeed0` / `WheelSlip0` / `WheelStride` | four wheel speeds and slip ratios |

The base address is the RPM address (like `E` in NFS 2015), so offsets can be
negative. The plugin reads the map at start, so it can be updated without a
rebuild.

## Detection workflow (tools/)

The tools are Python 3 with `numpy`, read-only (`OpenProcess` +
`ReadProcessMemory`), and need the game running. If the game runs elevated,
run the terminal as administrator too.

1. `python tools/probe.py gear --watch`
   Find the gear artifact while sitting in the garage or free roam. The gear
   value should change when you shift. Saves `tools/work/gear.json`.

2. `python tools/probe.py record --secs 40`
   While driving: accelerate, shift through the gears, brake, stop. Records the
   memory window (`±0x800` bytes) around the gear artifact, plus the gear
   value, every 50 ms. Stay in the same car.

3. `python tools/probe.py analyze`
   Lists changing floats with their offset from the gear artifact, min/max,
   correlation with the gear and tags (`rpm?`, `speed/wheel?`, `throttle?`).
   If nothing looks like RPM/speed, widen the window, e.g.
   `probe.py record --before 0x2000 --after 0x2000`, or record around another
   address found with `memscan.py`.

4. `python tools/probe.py watch ADDR [ADDR ...]`
   Print live f32 values at the candidate addresses to compare with the HUD
   (km/h, RPM, gear, throttle).

   If the fields are not near the gear artifact, use the generic scanner:
   `memscan.py record --secs 45` while driving (speed hunt: still -> drive ->
   still), `memscan.py refine --secs 30` (second drive, keeps smooth curves),
   `memscan.py show`, `memscan.py dump ADDR --len 0x400 --center`,
   `memscan.py diff ADDR --secs 10` (which nearby floats change),
   `memscan.py ptrs ADDR` (who points at it).

5. `python tools/probe.py fields --rpm ADDR --speed ADDR --idle ADDR --redline ADDR --gear ADDR --throttle ADDR`
   Once the addresses are known. Stores `tools/work/fields.json` with the
   offsets relative to the RPM address.

6. `python tools/ptrscan.py scan RPM_ADDR --out tools/work/chains.json`
   Walks backwards from the RPM address through pointer values until it reaches
   fixed offsets in `NeedForSpeedHeat.exe`. `--off0` lets the last offset be
   larger (0x5000 worked for NFS 2015).

7. Restart the game, drive in free roam, then:
   `python tools/ptrscan.py check tools/work/chains.json --sig block --keep tools/work/chains-keep.json`
   Keeps the chains that still resolve to a plausible block after the restart.
   `--sig gear` checks the gear artifact instead.

8. `python tools/probe.py live`
   Prints speed / RPM / gear / throttle / wheels through the resolved chains.
   This is the same data the plugin will use.

9. `python tools/probe.py apply --chains tools/work/chains-keep.json --ini E:\...\NFSHeatDualSenseTriggers.ini`
   Writes `Chain` and the field offsets into the plugin ini. Then rebuild the
   plugin (`./build.sh`) only if needed; no code change is required.

10. Verify in the game: `NFSHeatDualSenseTriggers.log` must show
    `car data found via chain N` and `first DSX packet sent`.

## Verified results

- Build identity (December 2026): the EA app install and the Steam install
  (build 10351341) ship the same `NeedForSpeedHeat.exe`, 336545280 bytes, SHA1
  `7315cb351c8acf4a1afc8b44667f61a94e7ddd16`. The map in this repo applies to
  both. The Steam hash `b6e96d23cbd9e29b7eba4078407ba94985b02d74` (336543232
  bytes) reported on Nexus is a different build and needs its own map.
- Speed and wheel speeds are confirmed: speed is m/s (48.8 m/s showed as
  176 km/h on the HUD) and the wheels are rad/s (wheel radius ~0.36 m at steady
  speed).
- Live values: idle 846.768, redline 6795, throttle 0..1, gear raw u32
  (`0` = R, `1` = N, `2` = 1st, ...). The HUD gear is offset by one from the
  raw value in some cars (`g=5` showed as HUD 4); the shift detection uses the
  raw change only, so it still works.
- The sanity check in `main.cpp` (`readTelemetry`) accepts these Heat ranges:
  idle floats, redline floats, gear <= 10, speed < 150 m/s and throttle
  -0.1..1.1.
- The 16 chains in `tools/work/chains-keep.json` were resolved after a game
  restart and the plugin logged `car data found via chain 8` while driving.
- Slip is derived from the wheel speeds, so wheelspin and wheel-lock
  thresholds can differ from NFS 2015 by up to about 10 % because the wheel
  radius is an approximation. The effect strengths and haptics are the same.
