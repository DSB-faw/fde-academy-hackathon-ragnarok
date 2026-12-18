"""Read every scan, photo and recording once through the free vision/audio models and cache the result.

Free models are often busy (429/503), so this keeps retrying each file with a pause until all are cached.
Run it before starting the app:  python tools/prefetch_media.py [DATA_DIR]
"""
import os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
import fitz, glob
import llm
from ingest import OCR_PROMPT, AUDIO_PROMPT, sha

data = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "data")
jobs = []
for path in sorted(glob.glob(os.path.join(data, "documents", "**", "*"), recursive=True)):
    n = path.lower()
    if os.path.basename(path).startswith(("~$", ".")):
        continue
    if n.endswith(".pdf"):
        try:
            doc = fitz.open(path)
        except Exception:
            continue
        if doc.needs_pass:
            continue
        for pg in doc:
            area = pg.rect.width * pg.rect.height
            share = sum(r.width * r.height for x in pg.get_images() for r in pg.get_image_rects(x[0])) / area
            if share > 0.15 or len(pg.get_text().strip()) < 40:
                png = pg.get_pixmap(dpi=150).tobytes("png")
                jobs.append(("image", path, png, sha(png)))
    elif n.endswith((".png", ".jpg", ".jpeg")):
        raw = open(path, "rb").read()
        png = fitz.Pixmap(raw).tobytes("png") if not n.endswith(".png") else raw
        jobs.append(("image", path, png, sha(raw)))
    elif n.endswith(".wav"):
        raw = open(path, "rb").read()
        jobs.append(("audio", path, raw, sha(raw)))
print(len(jobs), "media files to read")
pending = jobs
for round_ in range(60):
    left = []
    for kind, path, data_, h in pending:
        try:
            r = llm.read_image(data_, OCR_PROMPT, h) if kind == "image" else llm.transcribe_audio(data_, AUDIO_PROMPT, h)
            print("OK", os.path.basename(path), r["model"], repr(r["text"][:80]), flush=True)
        except Exception as e:
            print("busy", os.path.basename(path), str(e)[:100], flush=True)
            left.append((kind, path, data_, h))
    pending = left
    if not pending:
        break
    time.sleep(30)
print("still unread:", [os.path.basename(p) for _, p, _, _ in pending])
