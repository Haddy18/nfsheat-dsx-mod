# NFS Heat DSX mod

![Need for Speed Heat](docs/cover-keyart.jpg)

Adaptive triggers, haptics, rumble and lightbar for **Need for Speed Heat** on
PC, through [DSX](https://store.steampowered.com/app/1812620/DSX/).

Same effect logic and settings as the
[nfs2015-dsx-mod](https://github.com/Haddy18/nfs2015-dsx-mod), with the car
data map in the `.ini` so it can be updated without a rebuild. No
TrueControllerFix and no direct HID access.

## What it does

| Input | Effect |
|---|---|
| R2, accelerating | resistance grows with the throttle, and gets firmer on wheelspin |
| R2, rev limiter | a light buzz near the redline |
| L2, braking | resistance grows with the deceleration, and gets firmer when the front wheels lock |
| Gear change | a short blip on both triggers |
| Impacts, wheelspin, wheel lock, gear change, engine | haptics (rumble on a pad without haptics) |
| Lightbar | blue cruising or standing still, green to yellow to red while accelerating with RPM, red braking, red/white blink at the rev limiter |

Everything switches off in menus, on pause, while loading and when standing
still, and the triggers and lightbar return to your DSX profile.

## Requirements

- Need for Speed Heat on PC (`NeedForSpeedHeat.exe`).
- An ASI loader in the game folder: `dinput8.dll` next to `NeedForSpeedHeat.exe`
  (for example [Ultimate ASI Loader](https://github.com/ThirteenAG/Ultimate-ASI-Loader)).
- A DualSense for haptics. A DualShock 4 gets rumble instead.
- DSX 3.2 or newer, running.
- In DSX: **Settings → Networking → Mod System** on (or **Incoming UDP** on,
  used as fallback), and the **Xbox** or **PS4** profile for the game. Do not
  use a PS5 profile.
- Steam Input disabled for the game (Properties → Controller → Disable Steam
  Input).

## Install

1. Download `nfsheat-dsx-0.3.2.zip` from the
   [releases page](https://github.com/Haddy18/nfsheat-dsx-mod/releases).
2. Copy these files into `...\Need for Speed Heat\scripts\`:
   `NFSHeatDualSenseTriggers.asi`, `NFSHeatDSXHelper.exe`,
   `NFSHeatDualSenseTriggers.ini`.
3. Start the game. There is no key to press and no menu to open.

To remove the mod, delete the three files from `scripts`.

## Verify

- `scripts\NFSHeatDualSenseTriggers.log`: says the DSX queue is ready, the
  helper started, whether the telemetry map was read, and whether car data was
  found.
- `%LOCALAPPDATA%\nfsheat-dsxhelper.log`: says pipe or UDP, DSX replies and
  diagnostics.
- DSX Settings → Networking live feed shows packets from `nfsheat-dsx`.

## If it does not work

Check these in order. After each change, restart DSX and the game.

1. **DSX Mod System.** In DSX open **Settings → Networking** and turn on **Mod
   System** (and **Incoming UDP** as fallback). Turn on adaptive triggers,
   lights and haptics/rumble. DSX must run before the game.
2. **Right controller profile.** In DSX set the profile for this game to
   **Xbox** or **PS4**. Do not use a **PS5** profile: the game does not see
   that virtual controller.
3. **Disable Steam Input.** On Steam, right-click the game → **Properties →
   Controller → Disable Steam Input**. Also turn off Steam controller support
   in **Steam → Settings → Controller** while testing, and any controller
   option inside the game.
4. **Hide the real controller with HidHide.** Without it the game may see both
   the real DualSense and the DSX virtual pad (double input, no effect, or the
   car does not respond). Install HidHide, open its Configuration Client,
   enable **Device Hiding**, select the physical controller, and add DSX and
   `NeedForSpeedHeat.exe` to the Applications tab. Reconnect the pad. Do this
   once for USB and once for Bluetooth.
5. **Close other controller tools.** DS4Windows, reWASD, JoyShockMapper and
   x360ce must not run together with DSX.
6. **Test with a USB cable.** Use a data cable and check Windows sees the pad
   in `joy.cpl`. Haptics need USB; some effects are limited over Bluetooth.
7. **One controller.** Disconnect extra pads, wheels or joysticks, or select
   your DualSense in DSX. The mod sends to controller index `0`.
8. **Same elevation.** If the game runs as administrator, run DSX as
   administrator too.
9. **Check the logs.** If DSX receives packets but the game has no effects,
   the problem is the profile or Steam Input. If DSX receives nothing, the
   problem is the install or the car data map (a game update can break it;
   the map is in the `.ini`, see
   [docs/nfs-heat-detection.md](docs/nfs-heat-detection.md)).
10. **A DualShock 4** has no haptics; the mod sends rumble instead.

To report a bug, open an issue with the **Bug report** template and send both
logs from the same session as text files. Steps and full details are in
[docs/reference.md](docs/reference.md).

## Settings

`NFSHeatDualSenseTriggers.ini` next to the `.asi` holds every number:
throttle, brake, wheelspin, wheel lock, rev limiter, shift blip, collisions,
smoothing, rumble, lightbar colours, the log and the `[Telemetry]` car data
map. Close the game, edit, start again. Every key is commented in the file;
see [docs/reference.md](docs/reference.md#settings).

## Build and contributing

Build and pull request rules are in
[docs/reference.md](docs/reference.md#build). Bug reports and pull requests
are welcome; keep the code, comments and docs in English.

## Credits

- Original mod: **kovapatrik**,
  [NFSDualSenseTriggers v0.5.0](https://github.com/kovapatrik/nfs2015-dualsense)
  (MIT). The telemetry reading, effect logic and settings are theirs; this
  edition only replaces the output with DSX packets.
- NFS Heat gear anchor:
  [x0reaxeax/nfsheat-hshifter](https://github.com/x0reaxeax/nfsheat-hshifter)
  (GPL-3.0, used only as a reference for the gear pattern).
- Trigger effect documentation: Nielk1.
- Effect design informed by Gran Turismo 7, the F1 games,
  [ForzaDualSense](https://github.com/patmagauran/ForzaDualSense) and
  [HorizonHaptics](https://github.com/haritha99ch/HorizonHaptics).
- DSX Mod System helper pattern: the Watch Dogs DSX mod by Haddy18.
- Game key art: Electronic Arts / Ghost Games. Used only to identify the game.

## License

MIT, see [LICENSE](LICENSE).
