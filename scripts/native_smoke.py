"""Real native ApexCore slice inside the image, the same calls the server makes."""
import hashlib, sys, time
from pathlib import Path
sys.path.insert(0, "/app"); sys.path.insert(0, "/app/validation")
from server.chains import apex_core as ac
stl = Path(sys.argv[1])
t = time.time()
prepped, meta = ac.prepare_belt_stl(stl)
text, report = ac._slice_native(prepped, meta, None)
lines = text.splitlines()
assert len(lines) > 1000, "native G-code too short"
assert not any(l.startswith(("M562", "M567")) for l in lines), "forbidden M562/M567"
print("native slice ok", round(time.time() - t, 1), "s", len(lines), "lines", hashlib.sha256(text.encode()).hexdigest()[:12])
