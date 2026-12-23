"""Inventory the pilot ZIP without modifying it. Prints counts only, no cell values.

  python scripts/inspect_pilot_pack.py path/to/pack.zip
"""
import csv
import io
import json
import sys
import zipfile
from collections import Counter

with zipfile.ZipFile(sys.argv[1]) as z:
    for info in (i for i in z.infolist() if not i.is_dir()):
        name = info.filename
        print(f"\n## {name} ({info.file_size} bytes)")
        ext = name.rsplit(".", 1)[-1].lower()
        if ext not in {"csv", "json", "jsonl"}:
            print("review manually")
            continue
        text = z.read(info).decode("utf-8-sig")
        if ext == "csv":
            rows = list(csv.DictReader(io.StringIO(text)))
        elif ext == "jsonl":
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            rows = json.loads(text)
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            print("not a flat list of records; review manually")
            continue
        fields = sorted({str(k) for r in rows for k in r})
        dupes = sum(n - 1 for n in Counter(json.dumps(r, sort_keys=True, default=str) for r in rows).values())
        print("records:", len(rows), "| exact duplicates:", dupes)
        for f in fields:
            print(f"  {f}: missing={sum(r.get(f) in (None, '') for r in rows)}")
