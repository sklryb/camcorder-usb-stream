# USB Protocol Notes

## Enumeration

- VID:PID `054c:0045` (`Sony Corp. Digital Imaging Video`), full-speed USB.
- Interface 0: vendor-specific class, alternate settings 0..7.
  - Endpoint `0x81`: isochronous IN, 8-byte sync/header packets.
  - Endpoint `0x82`: isochronous IN, video payload; max packet size 256..1023 depending on alt setting (alt 3 = 512 bytes chosen).
  - Alt 0 has zero-size endpoints; streaming starts after selecting an alternate setting.
- Interface 1: USB Audio control (standard driver).
- Interface 2: USB Audio streaming, alt 1, endpoint `0x83`, 16 kHz stereo S16_LE (`wMaxPacketSize=64`).

## Vendor registers

The camcorder exposes registers over vendor control requests:

- Write: `bmRequestType=0x40`, `bRequest=0x88`, `wValue=0`, `wIndex=reg`, `wLength=1`, data byte.
- Read: `bmRequestType=0xC0`, `bRequest=0x88`, `wValue=0`, `wIndex=reg`, `wLength=1`.
- Block writes: same request with `wLength=64` (quantization/Huffman tables loaded via `wIndex=0x80`/`0xc0`).

The full initialization sequence replayed by this project was extracted from Sony's Windows driver and stored in `data/init_ops.json`. It configures audio power, sensor/video mode, resolution (320x240 PAL -> internal 320x288, UYVY), frame rate (25 fps), quantization tables, and finally enables video streaming via registers `0x70`/`0x00`.

## Video framing

After initialization, the camera streams 25 frames/s:

- Video bytes are split by an in-band 6-byte marker `ff ff ff ff ff ff`.
- Each frame starts with that marker followed by a 2-byte little-endian frame counter/timestamp, then the compressed Sony bitstream. The driver strips 8 bytes total (LongHeader 4 + in-band header 4).
- Frame counter increments by 40 ms per frame (25 fps).
- Audio packets from endpoint `0x83` are raw PCM samples, concatenated in capture order.

## Decoding

The decoder was reverse-engineered from `sonyhcs.sys`:

- `DecoderInit` initializes the `CDecoder` object (`0x450bf`).
- `DecoderStartCapture` configures dimensions, color mode (UYVY / HUFF422), and scale-factor tables (`0x454c9`).
- Frame descriptor fields: source bitstream pointer/length, destination frame buffer (UYVY, 153600 bytes = 320x240x2), context, frame context.
- `DecoderDecodeAndFeedback` decodes one frame into the destination buffer.

The driver code path validates bit consumption and outputs UYVY bytes that ffmpeg accepts with `-pix_fmt uyvy422`.
