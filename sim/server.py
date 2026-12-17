"""Local WhatsApp-style simulator for MedCheck. Runs the REAL agent with a fake
clock, fake channel and fake model: no accounts, no keys.
    python sim/server.py     then open http://localhost:8090"""
import json, os, sys, threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from medcheck.clock import FakeClock
from medcheck.store import Store
from medcheck.agent import MedCheckAgent
from medcheck.channel import Channel
from medcheck.brain import FakeModel, FakeWhisper, OpenRouterModel
import time
from medcheck.__main__ import load_env

load_env()
AI_KEY = os.environ.get("OPENROUTER_API_KEY")
AI_MODEL = os.environ.get("OPENROUTER_MODEL", "google/gemini-3.1-flash-lite")
AI_CALLS = []

class TracedModel(FakeModel):
    """Live LLM for reply understanding (same as production); the rest stays
    keyword rules, exactly like the real agent. Falls back to rules if the call fails."""
    def __init__(self):
        self.ai = OpenRouterModel(AI_KEY, AI_MODEL)
    def parse_reply(self, text):
        t0 = time.time()
        try:
            r = self.ai.parse_reply(text); err = None
        except Exception as e:
            r = FakeModel.parse_reply(self, text); err = str(e)[:80]
        AI_CALLS.append({"input": text, "result": r["result"], "ms": int((time.time() - t0) * 1000),
                         "error": err})
        del AI_CALLS[:-8]
        return r

START = datetime(2026, 12, 16, 7, 59)
NAMES = {"DAD": "Dad", "GP1": "Grandma", "GP2": "Grandpa"}
LOCK = threading.Lock()
S = {}

class SimChannel(Channel):
    def __init__(self, log, clock):
        self.log, self.clock = log, clock
    def _add(self, to, text, kind, buttons=None):
        self.log.append({"chat": to, "from": "bot", "text": text, "kind": kind,
                         "buttons": buttons or [], "time": self.clock.now().strftime("%I:%M %p").lstrip("0")})
    def send_text(self, chat_id, text, buttons=None):
        self._add(chat_id, text, "text", buttons)
    def send_voice_note(self, chat_id, text, audio_path=None):
        self._add(chat_id, text, "voice")
    def download_media(self, media_id, dest_path):
        return dest_path

def reset():
    log, clock = [], FakeClock(START)
    ch, whisper = SimChannel(log, clock), FakeWhisper()
    AI_CALLS.clear()
    agent = MedCheckAgent(Store(), ch, TracedModel() if AI_KEY else FakeModel(), whisper, clock, dad_id="DAD",
                          gp_ids=["GP1", "GP2"], names={"GP1": "Grandma", "GP2": "Grandpa"})
    for m in [("Crocin", "500mg", ["8:00 AM", "8:00 PM"], "GP1", 10),
              ("Metformin", "500mg", ["8:00 AM", "8:00 PM"], "GP1", 40),
              ("Amlodipine", "5mg", ["9:00 AM"], "GP2", 30),
              ("Atorvastatin", "10mg", ["9:00 PM"], "GP2", 12)]:
        agent.store.add_medicine(*m)
    S.update(log=log, clock=clock, agent=agent, whisper=whisper)

def user_msg(who, text, kind="text"):
    S["log"].append({"chat": who, "from": "user", "text": text, "kind": kind, "buttons": [],
                     "time": S["clock"].now().strftime("%I:%M %p").lstrip("0")})

def advance(mins):
    for _ in range(mins):
        S["clock"].advance(minutes=1)
        S["agent"].tick()

def act(d):
    a, who = d["act"], d.get("who")
    ag = S["agent"]
    if a == "button":
        user_msg(who, d["label"]); ag.handle_button(who, d["label"])
    elif a == "text":
        user_msg(who, d["text"]); ag.handle_message(who, text=d["text"])
    elif a == "voice":
        S["whisper"].fixtures["vn"] = d["text"]
        user_msg(who, "Voice note 0:04", "voice"); ag.handle_message(who, voice_ref="vn")
    elif a == "advance":
        advance(int(d["minutes"]))
    elif a == "jump":
        h, m = map(int, d["to"].split(":"))
        now = S["clock"].now()
        target = now.replace(hour=h, minute=m, second=0)
        if target <= now:
            target = target.replace(day=now.day) + __import__("datetime").timedelta(days=1)
        advance(int((target - now).total_seconds() // 60))
    elif a == "sunday":
        ag.sunday_report()
    elif a == "heartbeat":
        ag.daily_heartbeat()
    elif a == "reset":
        reset()

def state():
    c = S["clock"].now()
    return {"clock": c.strftime("%a %d %b, %I:%M %p"), "log": S["log"],
            "ai": {"live": bool(AI_KEY), "model": AI_MODEL, "calls": AI_CALLS},
            "stock": [{"name": m["name"], "person": NAMES.get(m["person"]), "stock": m["stock"]}
                      for m in S["agent"].store.list_medicines()]}

class H(BaseHTTPRequestHandler):
    def _send(self, code, body, ctype="application/json"):
        self.send_response(code); self.send_header("Content-Type", ctype); self.end_headers()
        self.wfile.write(body if isinstance(body, bytes) else body.encode())
    def do_GET(self):
        if self.path == "/state":
            with LOCK: self._send(200, json.dumps(state()))
        else:
            self._send(200, open(os.path.join(os.path.dirname(__file__), "index.html"), "rb").read(), "text/html; charset=utf-8")
    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        with LOCK:
            try: act(d)
            except Exception as e: print("action error:", e)
            self._send(200, json.dumps(state()))
    def log_message(self, *a): pass

if __name__ == "__main__":
    reset()
    print("MedCheck simulator on http://localhost:8090")
    HTTPServer(("127.0.0.1", 8090), H).serve_forever()
