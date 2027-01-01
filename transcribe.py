import glob, subprocess
import numpy as np
from faster_whisper import WhisperModel
m = WhisperModel("small.en", device="cpu", compute_type="int8")
for f in sorted(glob.glob("out/*.mp3")) + ["aired.mp3"]:
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", f, "-f", "f32le", "-ac", "1", "-ar", "16000", "-"], capture_output=True, check=True).stdout
    print("##", f); print(" ".join(s.text.strip() for s in m.transcribe(np.frombuffer(raw, np.float32), beam_size=5)[0]), flush=True)
