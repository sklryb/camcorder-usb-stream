# Usage, setup and troubleshooting

## USB permissions

The project needs raw read/write access to the camcorder USB node and on Linux the kernel normally binds `snd-usb-audio` to interfaces 1/2. Run the helper once after plugging in or replugging:

```bash
sudo ./scripts/prep_usb.sh
```

It is intentionally volatile and portable: it installs no udev rules or files under `/etc`. It finds the device by `054c:0045`, chowns `/dev/bus/usb/BBB/NNN` to the invoking sudo user's primary group with mode `0660` (or use `--user NAME`), and unbinds `snd-usb-audio` only from the camcorder's own interfaces. Replugging or rebooting restores kernel defaults.

## Bandwidth and diagnostics

Rebuild with `make -C native` before using this version. Both modes try setting 6 first (896 bytes per video packet). If the controller cannot allocate bandwidth at startup, the helper drains any submitted transfers and retries down to setting 3. An explicit setting disables fallback.

```bash
python3 main.py --live --stats
python3 main.py --record clip.mp4 --seconds 60 --stats
python3 main.py --live --usb-alt 4 --stats
```

`--stats` prints cumulative counts every 100 live picture slots and at shutdown, or once after recording. `overflow_events` counts camera notifications, not failed pictures. `rejected` counts failed decodes; `framing_errors` counts discarded malformed spans and `counter_gaps` counts timestamp discontinuities. USB errors are reported separately by the native helper. `repeats` includes startup and reused pictures. `dropped` counts displaced queue entries in live mode or timing corrections in recordings. `new_fps` measures fresh pictures per second of audio-clock output, not display refresh. `audio_gaps_ms` includes empty startup slots.

`--no-init` skips the full vendor initialization. The helper still matches the camera packet limit to the selected USB setting.

## Recording

```bash
python3 main.py --record clip.mp4 --seconds 10
```

Then inspect with `ffprobe clip.mp4`. Rebuild with `make -C native` after updating to enable missing USB audio slot detection. The recording summary reports repeated and dropped pictures and estimated USB audio gaps filled with silence, including startup slots before trimming.

## Livestreaming

```bash
python3 main.py --live
```

This opens an ffplay window with live video/audio. Press Ctrl-C in the terminal to stop; the helper drains USB URBs and releases the interfaces cleanly.

Live mode uses uncompressed PCM as the playback clock. The `repeats` counter shows how often an old picture was used because a new one wasn't ready. Occasional repeats are expected on slower hosts and don't discard audio. If the playback queues fill, live mode reports a stall instead of silently dropping audio.

For a headless test (no display/audio hardware):

```bash
SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy python3 main.py --live --nodisp
```

## Troubleshooting

- `Sony camcorder 054c:0045 not found`: check `lsusb`; if missing, reconnect the camcorder and rerun `scripts/prep_usb.sh`.
- `claim if0` / `claim if2` fails with EBUSY: rerun `scripts/prep_usb.sh` as root.
- `ffplay exited` immediately: no graphical display or missing SDL audio/video output; try `--nodisp` or run in a desktop session.
- `No complete frames found`: camera did not stream; rerun with `--no-init` removed so the vendor register sequence is replayed.
- xHCI errors after stopping old experiments: `native/camcap` now drains URBs instead of discarding them; a replug and `prep_usb.sh` restores clean state.

## Error handling

The CLI validates inputs and environment before touching the camcorder:

- `--seconds` must be finite and `> 0`; output directory must exist and be writable.
- Checks for `ffmpeg`, `ffplay`, `unicorn`, `pefile`, and the native helpers/data files.
- Checks that the USB device node is readable and writable; otherwise tells you to run `scripts/prep_usb.sh`.
- `native/camcap` checks every USB claim/configure/write step, ignores SIGPIPE, reports the failing operation, drains pending isochronous URBs, and releases interfaces cleanly.
- `record.py` reports capture/decoder/ffmpeg failures, removes partial output files, and cleans temp directories.
- `decoder.py` validates the Sony decoder's output length and status, replaces corrupt pictures during recording, and fails if all frames are bad.
- `live.py` bounds its queues, reports if a FIFO writer fails, propagates child-process failures, and cleans up `camcap`/`ffmpeg`/`ffplay` on errors or Ctrl-C.
- `prep_usb.sh` requires root, checks the device exists, and reports unbind/chmod failures.
