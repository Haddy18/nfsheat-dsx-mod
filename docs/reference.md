# NFS Heat DSX mod — reference

Settings, how it works, build and contributing. For install and troubleshooting
see the [README](../README.md).

## Settings

`NFSHeatDualSenseTriggers.ini`, next to the `.asi`, holds every number. The mod
reads it when the game starts, so close the game, edit the file, and start
again. Delete the file, or a line, to use the built-in defaults. `0` is off,
`1` is on. Every key is commented in the file: throttle, brake, wheelspin,
wheel lock, rev limiter, shift blip, collisions, smoothing, rumble, lightbar
colours and the telemetry log (`LogTelemetry=1` writes the car data and the
chosen effects to `NFSHeatDualSenseTriggers.log` twice a second). `[Lightbar]`
holds the lightbar on/off switch, brightness, the colours (`IdleColor`,
`AccelLowColor`, `AccelMidColor`, `AccelHighColor`, `BrakeColor`,
`LimiterColor`, `LimiterBlinkColor`) as `R,G,B` and the limiter blink
(`LimiterBlink`, `LimiterBlinkHz`).

The strengths are the same as in the NFS 2015 mod: trigger resistance is 1-8
(`MinResistance`/`MaxResistance` 1..4 on R2, 1..7 on L2, wheelspin +3, wheel
lock towards 8, shift blip 4, rev-limiter buzz 2 at 30 Hz). The haptics use
the same mix, but the rumble motors are sent to DSX as haptics with a softer
square curve and `HapticsPercent` (`[Rumble]`, default 60; 0 = no haptics,
100 = the same level as the rumble motors). `[Telemetry]` holds the NFS Heat
car data map:

```ini
[Telemetry]
; module offset, then dereference offsets, then the final offset
Chain=0x4237218,0xf0,0x20,0x1130;...
Rpm=0
Speed=-236
Idle=-16
Redline=-12
Gear=80
Throttle=16
; optional: brake pedal 0..1; 0 = not mapped and the wheel-lock effect stays off
Brake=0
WheelSpeed0=-120
WheelSlip0=0
WheelStride=4
```

The offsets are relative to the resolved base (the engine RPM address, like in
NFS 2015), so they can be negative. `WheelSlip0=0` means the game stores no
slip ratio: the plugin derives it from the four wheel speeds (rad/s), the car
speed (m/s) and a wheel radius of 0.36 m.

## Tools: finding the NFS Heat map

`tools/` has read-only Python scanners (need Python 3 and `numpy`):

- `memscan.py`: Cheat-Engine style scanner (`scan`, `next`, `show`, `watch`,
  `dump`, `diff`, `ptrs`, `record`, `refine`, `aob`, `peek`).
- `ptrscan.py`: pointer-chain scanner (`scan`, `check`).
- `probe.py`: guided NFS Heat workflow (`gear`, `record`, `analyze`, `watch`,
  `fields`, `live`, `apply`).

Quick start, with the game running and the car in free roam:

```bash
python tools/probe.py gear
python tools/probe.py record --secs 40     # drive: accelerate, shift, brake, stop
python tools/probe.py analyze
```

Full steps, the known NFS Heat anchors and the final map are in
[docs/nfs-heat-detection.md](nfs-heat-detection.md).

## How it works

- A background thread resolves the pointer chain from `[Telemetry] Chain`,
  reads the car's engine block through it, and derives the trigger effects and
  rumble with the same logic and the same strengths as the NFS 2015 mod.
- Packets go through shared memory (`Local\NFSHeatDsxQueue`) to
  `NFSHeatDSXHelper.exe`, a separate process, because DSX ignores trigger
  packets sent from inside the game process. The plugin starts the helper when
  the game starts.
- While accelerating, the lightbar colour is interpolated from green at low
  RPM to yellow in the middle and red at the redline, and it blinks between
  red and white at the rev limiter. The colour changes are sent at most 30
  times a second to keep the gradient smooth.
- The helper sends `TriggerUpdate`, `Haptics` and `RGBUpdate` packets to DSX
  through the mod pipe (`\\.\pipe\DSX.Mod.v1`) and falls back to UDP with the
  port from `DSX_UDP_PortNumber.txt` (6969 by default). On a pad without haptics
  (a DualShock 4) it sends `Rumble` (type 9) instead. It sends a keep-alive
  every second, and sends `ResetToUserSettings` when the game closes or while
  paused, so the triggers and the lightbar go back to your DSX profile.

## Verify lines

- `scripts\NFSHeatDualSenseTriggers.log`: says the DSX queue is ready, the
  helper started, whether the telemetry map was read, and whether car data was
  found.
- `%LOCALAPPDATA%\nfsheat-dsxhelper.log`: says pipe or UDP, DSX replies and
  diagnostics.

## Build

```bash
./build.sh              # -> build/NFSHeatDualSenseTriggers.asi and build/NFSHeatDSXHelper.exe
./package.sh 0.3.1      # -> dist/nfsheat-dsx-0.3.1.zip
```

Needs MinGW-w64 (`x86_64-w64-mingw32-g++` and `x86_64-w64-mingw32-gcc`), for
example: `winget install BrechtSanders.WinLibs.POSIX.UCRT`.

There is no automated test suite: the only end-to-end check is a game session
with DSX, the logs, and the DSX **Settings → Networking** live feed.

## Contributing

Bug reports, fixes, new effects and updates for other game builds are welcome.
Open an issue before a larger change, so the approach stays in one line.

### Report a bug or a mod that does not work

Open an issue with the **Bug report** template. Send logs as text or files, not
screenshots, and send both from the **same game session**:

- `scripts\NFSHeatDualSenseTriggers.log` (in the game folder, next to the `.asi`)
- `%LOCALAPPDATA%\nfsheat-dsxhelper.log`

Before you start:

1. Close the game and delete both log files.
2. In `NFSHeatDualSenseTriggers.ini` set `LogTelemetry=1`.
3. Start DSX (**Settings → Networking → Mod System** on, **Xbox** or **PS4**
   profile for the game, not PS5), then the game.
4. Drive 2-3 minutes: accelerate, shift, brake to a stop, hit something.
5. Close the game and send both logs with the issue. Say the game version and
   store, mod version, DSX version, controller model and whether Steam Input is
   off.

### Pull requests

- One change per pull request. Say what it changes and why.
- The car data map is `[Telemetry]` in `NFSHeatDualSenseTriggers.ini`. To find
  or check a map, use the read-only scanners in `tools/` and follow
  [docs/nfs-heat-detection.md](nfs-heat-detection.md). A map update needs no
  code change.
- Play the change in game with DSX and send the logs from that session.
- New tunables go in the `.ini` comments, the built-in defaults in the code and
  the Settings section above.
- Keep the code, comments and docs in English.
- Contributions are MIT-licensed, like this project.
