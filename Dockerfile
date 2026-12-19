# Packs the assistant and LaneSure's data into one container for Google Cloud Run or any container host.
FROM python:3.12-slim
WORKDIR /srv
COPY app/requirements.txt app/requirements.txt
RUN pip install --no-cache-dir -r app/requirements.txt
COPY . .
# Scans and the helpline recording are read once by a vision/audio model and cached in app/cache/media.json,
# so the container needs no OCR engine. Set OPENROUTER_API_KEY (and optionally GEMINI_API_KEY) as secrets.
ENV LLM_CHAIN="https://openrouter.ai/api/v1|z-ai/glm-5.3:free|OPENROUTER_API_KEY,https://openrouter.ai/api/v1|nvidia/nemotron-3.5-lightning:free|OPENROUTER_API_KEY,https://openrouter.ai/api/v1|openrouter/free|OPENROUTER_API_KEY"
ENV PORT=8080
# Staff decisions go to app/decisions.db (or the temp folder if that is read-only). To keep them across restarts on
# Cloud Run, mount a volume and set DECISIONS_DB to a file on it, e.g. DECISIONS_DB=/mnt/state/decisions.db.
CMD ["python", "app/app.py"]
