import glob
from faster_whisper import WhisperModel
m = WhisperModel("small.en", device="cpu", compute_type="int8")
for f in sorted(glob.glob("*.mp3")):
    print("##", f); print(" ".join(s.text.strip() for s in m.transcribe(f, beam_size=5)[0]))
