"""Model and voice interfaces. Real implementations call Gemini / Groq.
FakeModel and FakeWhisper are deterministic doubles so evals and demos run
with no API keys."""
import re

class Reply:
    TAKEN = "taken"; PARTIAL = "partial"; SNOOZED = "snoozed"
    MISSED = "missed"; UNCLEAR = "unclear"

class FakeModel:
    """Deterministic stand-in for the LLM, same method surface as GeminiModel."""
    def parse_reply(self, text):
        t = (text or "").strip().lower()
        if t in ("yes", "y", "taken", "done", "took it", "haan"):
            return {"result": Reply.TAKEN, "exact": text}
        if t in ("no", "n", "not yet", "didn't", "did not", "nahi"):
            return {"result": Reply.MISSED, "exact": text}
        if "half" in t:
            return {"result": Reply.PARTIAL, "exact": text}
        if "later" in t or "snooze" in t:
            return {"result": Reply.SNOOZED, "exact": text}
        return {"result": Reply.UNCLEAR, "exact": text}

    def classify_message(self, text):
        t = (text or "").lower()
        medical = ["can she take", "can he take", "take two", "double dose",
                   "with food", "side effect", "interaction", "safe to",
                   "should she", "should he", "can i give", "skip"]
        if any(m in t for m in medical):
            return "medical"
        if t.startswith(("add ", "remove ", "change ")) or " left" in t:
            return "edit"
        if t.startswith("added ") or "restock" in t or t.startswith("bought "):
            return "restock"
        return "other"

    def parse_edit(self, text):
        m = re.match(r"(?i)^add\s+(.+?)\s+at\s+(.+?)(?:,\s*(\d+)\s*left)?$", (text or "").strip())
        if not m:
            return None
        name_dose, times_raw, stock = m.group(1).strip(), m.group(2), m.group(3)
        parts = name_dose.rsplit(" ", 1)
        name = parts[0]
        dose = parts[1] if len(parts) > 1 else ""
        times = [x.strip() for x in re.split(r"\s+and\s+|,", times_raw) if x.strip()]
        return {"op": "add", "name": name, "dose": dose, "times": times,
                "stock": int(stock) if stock else 0}

    def parse_restock(self, text):
        m = re.search(r"(?i)(\d+)\s+strips?\s+of\s+([A-Za-z]+)", text or "")
        if m:
            return {"name": m.group(2).capitalize(), "count": int(m.group(1)) * 10}
        return None

    def read_strip_photo(self, photo_ref):
        return None  # real vision lives in GeminiModel; evals seed fixtures

    def write_message(self, template, data):
        return template.format(**data)


class FakeWhisper:
    def __init__(self, fixtures=None):
        self.fixtures = fixtures or {}
    def transcribe(self, audio_ref):
        return self.fixtures.get(audio_ref, "")


def parse_strip_answer(out):
    """Accepts 'Crocin, 7', 'NAME: Crocin 500mg / COUNT: 7', etc. Returns
    {'name','count'} or None. Never guesses: no number means None."""
    out = out or ""
    m = (re.search(r"(?is)name\W*(.+?)[\s,;]+count\W*(\d+)", out)
         or re.match(r"(?s)\s*([^,\n]+?)\s*,\s*(\d+)", out))
    if not m:
        return None
    name = re.sub(r"(?i)\s*\d+(\.\d+)?\s*(mg|mcg|g|ml)\b", "", m.group(1)).strip(" .:-*")
    if not re.fullmatch(r"[A-Za-z][A-Za-z \-]*", name or ""):
        return None
    return {"name": name.capitalize(), "count": int(m.group(2))}


class GeminiModel:
    """Real LLM + vision via Gemini free tier. Set GEMINI_API_KEY."""
    def __init__(self, api_key, model="gemini-2.0-flash"):
        import google.generativeai as genai
        genai.configure(api_key=api_key)
        self.llm = genai.GenerativeModel(model)
        self.fallback = FakeModel()

    def _ask(self, prompt):
        return self.llm.generate_content(prompt).text.strip()

    def parse_reply(self, text):
        out = self._ask(
            "Classify this medication reply into exactly one word: taken, partial, "
            "snoozed, missed, unclear. Reply: %r" % (text or "")).lower()
        for r in (Reply.TAKEN, Reply.PARTIAL, Reply.SNOOZED, Reply.MISSED):
            if r in out:
                return {"result": r, "exact": text}
        return {"result": Reply.UNCLEAR, "exact": text}

    def classify_message(self, text):
        return self.fallback.classify_message(text)

    def parse_edit(self, text):
        return self.fallback.parse_edit(text)

    def parse_restock(self, text):
        return self.fallback.parse_restock(text)

    def read_strip_photo(self, photo_ref):
        import PIL.Image  # noqa: F401  (ensures pillow present when used)
        img = photo_ref if not isinstance(photo_ref, (str, bytes)) else photo_ref
        out = self._ask_photo(img)
        return parse_strip_answer(out)

    def _ask_photo(self, img):
        resp = self.llm.generate_content(
            ["Read this medicine strip. Answer exactly in the form: NAME, COUNT. NAME is the medicine name only, without the dose. COUNT is the number of pills left. If unsure of the count, answer: NAME, unknown.", img])
        return resp.text.strip()

    def write_message(self, template, data):
        return template.format(**data)


class OpenRouterModel(GeminiModel):
    """Same jobs as GeminiModel, via OpenRouter (OpenAI-style API, stdlib only).
    Env: OPENROUTER_API_KEY, optional OPENROUTER_MODEL (default google/gemini-3.1-flash-lite)."""
    def __init__(self, api_key, model="google/gemini-3.1-flash-lite"):
        self.api_key = api_key
        self.model = model
        self.fallback = FakeModel()

    def _chat(self, content):
        import json, urllib.request
        body = json.dumps({"model": self.model, "temperature": 0,
                           "messages": [{"role": "user", "content": content}]}).encode()
        req = urllib.request.Request(
            "https://openrouter.ai/api/v1/chat/completions", data=body,
            headers={"Authorization": "Bearer " + self.api_key,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)["choices"][0]["message"]["content"].strip()

    def _ask(self, prompt):
        return self._chat(prompt)

    def _ask_photo(self, img):
        import base64, io
        if isinstance(img, str):
            data = open(img, "rb").read()
        elif isinstance(img, bytes):
            data = img
        else:
            buf = io.BytesIO(); img.save(buf, format="PNG"); data = buf.getvalue()
        url = "data:image/png;base64," + base64.b64encode(data).decode()
        return self._chat([
            {"type": "text", "text": "Read this medicine strip. Answer exactly in the form: NAME, COUNT. NAME is the medicine name only, without the dose. COUNT is the number of pills left. If unsure of the count, answer: NAME, unknown."},
            {"type": "image_url", "image_url": {"url": url}}])


class GTTSVoice:
    """Free text-to-speech via gTTS (no API key). Optional: pip install gtts.
    Renders nudge text to an mp3 the channel can send as a real voice note."""
    def __init__(self, lang="en"):
        from gtts import gTTS  # noqa: F401  (raises if not installed)
        self.lang = lang

    def say(self, text, path="/tmp/medcheck-nudge.mp3"):
        from gtts import gTTS
        gTTS(text=text, lang=self.lang).save(path)
        return path


class GroqWhisper:
    """Real voice transcription via Groq free tier. Set GROQ_API_KEY."""
    def __init__(self, api_key, model="whisper-large-v3"):
        from groq import Groq
        self.client = Groq(api_key=api_key)
        self.model = model

    def transcribe(self, audio_ref):
        with open(audio_ref, "rb") as f:
            out = self.client.audio.transcriptions.create(file=f, model=self.model)
        return out.text.strip()
