"""Voice the whole Jan 1 script once, for the time and memory only. No audio is kept."""
import json, resource, time
from kokoro import KPipeline
V = {"riley": ("af_heart", 1.0), "casey": ("am_michael", 1.1)}
t0 = time.time(); pipe = KPipeline(lang_code="a", repo_id="hexgrad/Kokoro-82M"); load = time.time() - t0
t0 = time.time(); speech = 0.0; empty = 0
for t in json.load(open("full.json")):
    v, s = V[t["host"]]; n = sum(len(r.audio) for r in pipe(t["text"], voice=v, speed=s)); speech += n / 24000; empty += n == 0
work = time.time() - t0
print(f"model load {load:.0f}s; speech {speech/60:.1f} min; work {work/60:.1f} min; ratio {work/speech:.2f}; empty turns {empty}; peak memory {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e6:.1f} GB")
