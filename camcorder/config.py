from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
NATIVE = ROOT / "native"
SONYHCS = DATA / "sonyhcs.sys"
INIT_OPS = DATA / "init_ops.json"
CTRL = NATIVE / "ctrl"
CAMCAP = NATIVE / "camcap"

WIDTH, HEIGHT, FPS = 320, 240, 25
FRAME_BYTES = WIDTH * HEIGHT * 2
AUDIO_RATE, AUDIO_CH = 16000, 2
AUDIO_BYTES_PER_SEC = AUDIO_RATE * AUDIO_CH * 2
