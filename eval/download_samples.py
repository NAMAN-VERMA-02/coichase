"""Fetch the public sample certificates listed in labels.json into eval/samples/."""
import json
import urllib.request
from pathlib import Path

HERE = Path(__file__).parent
(HERE / "samples").mkdir(exist_ok=True)
for name, label in json.loads((HERE / "labels.json").read_text()).items():
    if name.startswith("_") or (HERE / "samples" / name).exists():
        continue
    request = urllib.request.Request(label["source"], headers={"User-Agent": "Mozilla/5.0"})
    data = urllib.request.urlopen(request, timeout=60).read()
    if not data.startswith(b"%PDF-"):
        print(f"{name}: not a PDF any more, skipped ({label['source']})")
        continue
    (HERE / "samples" / name).write_bytes(data)
    print(f"{name}: {len(data):,} bytes")
