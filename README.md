# Sony DCR-TRV140E USB Capture

Capture video and audio from a Sony DCR-TRV140E (USB ID `054c:0045`) on Linux, decode the camcorder's proprietary USB video stream using the original Sony codec, and save it with ffmpeg or livestream it through ffplay.

The camcorder is **not UVC/UAC**. Its video interface is vendor-specific, so normal tools like OBS, V4L2, or `ffmpeg -f v4l2` do not work. This project drives the camcorder's vendor registers, captures the raw isochronous USB endpoints, decodes the Sony Huffman/DCT stream via `sonyhcs.sys` under emulation, and feeds raw video/audio to ffmpeg.

> [!NOTE]
> AI disclaimer: This project was entirely vibecoded.

## Quick start

```bash
# 1. One-time (per replug) USB permissions + detach snd-usb-audio from the vendor streaming interface
sudo ./scripts/prep_usb.sh

# 2. Check the camcorder is visible
python3 main.py --check

# 3. Record a 10 second clip
python3 main.py --record output.mp4 --seconds 10

# 4. Livestream through ffplay (Ctrl-C to stop)
python3 main.py --live
```

## Requirements

- Linux USB access (root for `scripts/prep_usb.sh`, or equivalent udev rule)
- `ffmpeg` and `ffplay`
- `gcc` and `make`
- Python 3 with `unicorn` and `pefile`

Install Python dependencies:

```bash
pip install -r requirements.txt
```

On Debian/Ubuntu you can alternatively use system packages: `sudo apt install python3-unicorn python3-pefile`.

Build the native helpers after updating (required for matched USB bandwidth):

```bash
make -C native
```

`scripts/prep_usb.sh` is volatile: it installs no udev rules or `/etc` files, only grants the invoking user (or `--user USER`) access to the current USB device node and unbinds `snd-usb-audio` from that camcorder's interfaces only.

## CLI options

```
python3 main.py --live
python3 main.py --record FILE [--seconds N]
python3 main.py --check
```

| Option | Meaning |
| --- | --- |
| `--live` | Live playback through ffplay (raw video and PCM in a local NUT pipe). |
| `--record FILE` | Record a clip to `FILE` (mp4). |
| `--check` | Check whether USB device `054c:0045` is connected. |
| `--seconds N` | Recording duration for `--record` (default `10`). |
| `--no-init` | Skip replaying the camcorder vendor register initialization sequence. |
| `--nodisp` | Add `-nodisp` to ffplay (audio-only / headless use). |
| `--device PATH` | Override auto-detected USB device path. |
| `--usb-alt {3,4,5,6}` | Force a USB bandwidth setting. By default capture starts at 6 and retries lower settings on bandwidth allocation failure. |
| `--stats` | Report USB errors, camera overflows, frame counts, effective new-picture rate and audio gaps. |
| `--quiet` | Suppress progress messages. |

## Project layout

```
main.py                  CLI entry point
camcorder/               Python package (device setup, decoder, recording, live streaming)
camcorder/emu.py         Minimal x86 emulator wrapper for sonyhcs.sys
camcorder/decoder.py     Frame extraction + Sony codec decoding + ffmpeg muxing
camcorder/record.py      Record pipeline
camcorder/live.py        Live ffplay pipeline
native/                  C helpers: camcap.c (USB isoch capture), ctrl.c (vendor control transfers)
data/                    sonyhcs.sys (Sony codec) and captured register init sequence
scripts/prep_usb.sh      Root helper: chmod USB node + unbind snd-usb-audio
docs/                    Protocol and architecture documentation
```

## Recording format

- Video: 320x240, 25 fps, UYVY422 decoded and encoded to H.264 by ffmpeg
- Audio: 16 kHz stereo S16_LE PCM, encoded to AAC by ffmpeg

See `docs/usage.md` for diagnostics and `docs/architecture.md` and `docs/protocol.md` for implementation details.
