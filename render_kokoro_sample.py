"""Voice turns.json with Kokoro-82M in two host pairings; print the timings."""
import json, subprocess, time
import numpy as np, soundfile as sf
from kokoro import KPipeline
SR = 24000
# riley, casey. Casey runs at 1.1, the speed the show sends to Chirp.
PAIRS = {"a": ("af_heart", "am_michael"), "b": ("af_bella", "am_fenrir")}
SPEED = {"riley": 1.0, "casey": 1.1}
turns = json.load(open("turns.json"))
t0 = time.time(); pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M"); print(f"load {time.time()-t0:.1f}s")
for name, (riley, casey) in PAIRS.items():
    voices = {"riley": riley, "casey": casey}; parts = []; work = speech = 0.0
    for i, t in enumerate(turns):
        t0 = time.time(); chunks = []
        for r in pipe(t["text"], voice=voices[t["host"]], speed=SPEED[t["host"]]):
            print(t["host"], r.phonemes); chunks.append(r.audio.numpy())
        a = np.concatenate(chunks); work += time.time() - t0; speech += len(a) / SR
        if i: parts.append(np.zeros(int(SR * t["pause_ms"] / 1000), dtype=a.dtype))
        parts.append(a)
    sf.write(f"{name}.wav", np.concatenate(parts), SR)
    out = f"kokoro-{name}-riley-{riley}-casey-{casey}.mp3"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", f"{name}.wav", "-af", "loudnorm=I=-18:TP=-1.5", "-ar", "44100", "-b:a", "128k", out], check=True)
    print(f"{out}: {speech:.1f}s speech, {work:.1f}s work, {work/speech:.2f} s/s, 22:43 show = {work/speech*1363/60:.1f} min")
