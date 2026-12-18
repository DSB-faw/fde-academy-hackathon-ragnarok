"""Calls to free models on OpenAI-compatible APIs, with a fallback chain and a disk cache.

Three jobs: text answers (LLM_CHAIN), reading images (VISION_MODELS) and transcribing audio (AUDIO_MODELS).
Every reply is cached by a hash of its prompt, so a repeated question or a re-ingest costs no quota.
"""
import base64
import hashlib
import json
import os
import re
import threading

import pii
import time

from openai import OpenAI

HERE = os.path.dirname(os.path.abspath(__file__))
_ENV = os.path.join(HERE, ".env")
if os.path.exists(_ENV):
    for _line in open(_ENV, encoding="utf-8-sig"):
        _key, _eq, _val = _line.strip().partition("=")
        if _eq and not _key.strip().startswith("#") and _val.strip():
            os.environ.setdefault(_key.strip(), _val.strip().strip('"').strip("'"))

OPENROUTER = "https://openrouter.ai/api/v1"
CACHE_DIR = os.environ.get("LLM_CACHE_DIR", os.path.join(HERE, "cache"))
# media.json: what the vision/audio models read from each file (committed, so a deploy needs no re-reading)
# answers.json: text-model replies to repeated prompts (local only)
_lock = threading.Lock()
_caches = {}


def _load_cache(name):
    if name not in _caches:
        try:
            _caches[name] = json.load(open(os.path.join(CACHE_DIR, name), encoding="utf-8"))
        except Exception:
            _caches[name] = {}
    return _caches[name]


def _save_cache(name):
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = os.path.join(CACHE_DIR, name)
        json.dump(_caches[name], open(path + ".tmp", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        os.replace(path + ".tmp", path)
    except Exception as e:  # a read-only disk on the server must not break answers
        print("cache not saved:", e)


def text_chain():
    out = []
    for m in os.environ.get("LLM_CHAIN", "").split(","):
        if m.count("|") == 2:
            out.append(m.split("|"))
    if not out:
        out = [[OPENROUTER, "z-ai/glm-5.3:free", "OPENROUTER_API_KEY"]]
    return out


def _client(base_url, key_env):
    key = os.environ.get(key_env, "") if key_env != "NONE" else "none"
    if not key:
        return None
    return OpenAI(base_url=base_url, api_key=key, timeout=45, max_retries=0)


def _anthropic_call(model, key_env, messages, max_tokens, deadline):
    """Claude through the Anthropic SDK (Messages API). Used for LLM_CHAIN entries whose base is 'anthropic'."""
    import anthropic
    client = anthropic.Anthropic(api_key=os.environ[key_env], timeout=max(10, deadline - time.time()), max_retries=0)
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    turns = [m for m in messages if m["role"] != "system"]
    resp = client.beta.messages.create(
        model=model, max_tokens=max(max_tokens, 4000), system=system, messages=turns,
        output_config={"effort": os.environ.get("CLAUDE_EFFORT", "low")},
        betas=["server-side-fallback-2026-07-01"], fallbacks="default")
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined")
    return "".join(b.text for b in resp.content if b.type == "text").strip()


def _call(chain, messages, max_tokens, json_mode, deadline):
    errors = []
    for base_url, model, key_env in chain:
        if time.time() > deadline:
            errors.append("out of time")
            break
        if base_url == "anthropic":
            if not os.environ.get(key_env):
                errors.append(f"{model}: no key")
                continue
            try:
                text = _anthropic_call(model, key_env, messages, max_tokens, deadline)
                if text:
                    return text, model
                errors.append(f"{model}: empty")
            except Exception as e:
                errors.append(f"{model}: {type(e).__name__} {str(e)[:120]}")
            continue
        client = _client(base_url, key_env)
        if client is None:
            errors.append(f"{model}: no key")
            continue
        try:
            kw = {"response_format": {"type": "json_object"}} if json_mode else {}
            out = client.chat.completions.create(model=model, messages=messages, max_tokens=max_tokens,
                                                 temperature=0, **kw)
            text = (out.choices[0].message.content or "").strip()
            if text:
                return text, model
            errors.append(f"{model}: empty")
        except Exception as e:
            errors.append(f"{model}: {type(e).__name__} {str(e)[:120]}")
    raise RuntimeError("; ".join(errors))


def cached(key_parts, fn, name="answers.json"):
    h = hashlib.sha256(json.dumps(key_parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    with _lock:
        c = _load_cache(name)
        if h in c:
            return c[h]
    val = fn()
    with _lock:
        c[h] = val
        _save_cache(name)
    return val


MODEL_SLOTS = threading.BoundedSemaphore(int(os.environ.get("MAX_MODEL_CONCURRENCY", "8")))

def complete(system, user, max_tokens=900, json_mode=True, budget_s=40):
    """Return the model's text for a prompt, from cache when the same prompt was asked before."""
    chain = text_chain()
    # personal data never leaves the app: names, phones, emails, ID and account numbers are masked here, the one
    # place text goes to a model, and names come back into the reply in code (pii.py)
    table = {}
    system, user = pii.scrub(system, table), pii.scrub(user, table)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def run():
        # free models are often briefly busy (429/500/503): go round the chain again after a short pause,
        # inside the same time budget, before giving up
        deadline, last = time.time() + budget_s, None
        for attempt in range(int(os.environ.get("TEXT_RETRIES", "3"))):
            try:
                text, _ = _call(chain, messages, max_tokens, json_mode, deadline)
                return text
            except Exception as e:
                last, wait = e, 2 * (attempt + 1)
                if not BUSY.search(str(e)) or time.time() + wait + 3 > deadline:
                    break
                time.sleep(wait)
        raise last
    # at most MAX_MODEL_CONCURRENCY model calls at once; a caller waits up to 30 s for a free slot
    if not MODEL_SLOTS.acquire(timeout=30):
        raise RuntimeError("Model capacity exceeded")
    try:
        return pii.restore(cached(["text", system, user], run), table)
    finally:
        MODEL_SLOTS.release()


BUSY = re.compile(r"\b(429|500|502|503|529)\b|InternalServerError|RateLimit|overload|busy|unavailable|high demand|"
                  r"timed? ?out|Timeout|APIConnectionError", re.I)


def parse_json(text):
    if not text:
        return None
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    s, e = t.find("{"), t.rfind("}")
    if s < 0 or e < 0:
        return None
    try:
        return json.loads(t[s:e + 1])
    except Exception:
        return None


def _retry(chain, messages, max_tokens, budget):
    """Free vision and audio models are often busy (429/503): go round the chain a few times with a pause."""
    deadline, last = time.time() + budget, None
    for attempt in range(int(os.environ.get("MEDIA_RETRIES", "2"))):
        try:
            text, model = _call(chain, messages, max_tokens, False, deadline)
            return {"text": text, "model": model}
        except Exception as e:
            last = e
            time.sleep(8 * (attempt + 1))
    raise RuntimeError(str(last))


GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/"


def _gemini(env):
    """Google's free Gemini tier, through its OpenAI-compatible endpoint, when GEMINI_API_KEY is set."""
    if not os.environ.get("GEMINI_API_KEY"):
        return []
    return [[GEMINI, m, "GEMINI_API_KEY"] for m in _models(env, "gemini-flash-latest,gemini-flash-lite-latest")]


def _models(env, default):
    return [m.strip() for m in os.environ.get(env, default).split(",") if m.strip()]


CLAUDE_VISION_MODEL = os.environ.get("CLAUDE_VISION_MODEL", "claude-opus-5-5")


def _claude_read(png_bytes, prompt):
    """Read one image with Claude (Messages API). Used when ANTHROPIC_API_KEY is set."""
    import anthropic
    client = anthropic.Anthropic(timeout=180)
    resp = client.beta.messages.create(
        model=CLAUDE_VISION_MODEL,
        max_tokens=16000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": base64.standard_b64encode(png_bytes).decode("utf-8")}},
            {"type": "text", "text": prompt}]}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("Claude declined to read the image")
    text = "".join(b.text for b in resp.content if b.type == "text").strip()
    if not text:
        raise RuntimeError("Claude returned no text")
    return {"text": text, "model": resp.model}


def read_image(png_bytes, prompt, file_hash):
    """Transcribe an image with a free vision model. Cached by file hash, so each file is read once."""
    def run():
        if os.environ.get("ANTHROPIC_API_KEY"):
            try:
                return _claude_read(png_bytes, prompt)
            except Exception as e:
                if "credit balance" in str(e) or "authentication" in str(e).lower():
                    os.environ["ANTHROPIC_API_KEY"] = ""  # no usable credit: skip Claude for the rest of this run
                print("Claude vision failed, trying the free models:", type(e).__name__, str(e)[:150])
        b64 = base64.b64encode(png_bytes).decode()
        chain = _gemini("GEMINI_VISION_MODELS") + [[OPENROUTER, m, "OPENROUTER_API_KEY"] for m in
                 _models("VISION_MODELS", "google/gemma-4-31b-it:free,nvidia/nemotron-3.5-super-vl:free")]
        messages = [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}}]}]
        return _retry(chain, messages, 2500, 300)
    return cached(["image", file_hash, prompt], run, "media.json")


def transcribe_audio(wav_bytes, prompt, file_hash):
    """Transcribe audio with a free audio-capable model. Cached by file hash."""
    def run():
        b64 = base64.b64encode(wav_bytes).decode()
        chain = [[OPENROUTER, m, "OPENROUTER_API_KEY"] for m in
                 _models("AUDIO_MODELS", "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free")] + _gemini("GEMINI_AUDIO_MODELS")
        messages = [{"role": "user", "content": [
            {"type": "text", "text": prompt},
            {"type": "input_audio", "input_audio": {"data": b64, "format": "wav"}}]}]
        return _retry(chain, messages, 3000, 300)
    return cached(["audio", file_hash, prompt], run, "media.json")
