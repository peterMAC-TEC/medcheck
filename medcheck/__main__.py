"""Run MedCheck.
  python -m medcheck           -> simulated demo with fakes (no keys needed)
  python -m medcheck --live    -> real run: WhatsApp webhook + ticker (needs .env)
"""
import os, sys, threading, time
from datetime import datetime

def load_env(path=".env"):
    if os.path.exists(path):
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())

def build_live():
    from .clock import Clock
    from .store import Store
    from .agent import MedCheckAgent
    from .channel import WhatsAppCloudAPI, TelegramChannel
    from .brain import GeminiModel, OpenRouterModel, GroqWhisper, FakeModel, FakeWhisper
    load_env()
    channel = None
    alert_channel = None
    if os.environ.get("WHATSAPP_TOKEN"):
        channel = WhatsAppCloudAPI(os.environ["WHATSAPP_TOKEN"],
                                   os.environ["WHATSAPP_PHONE_NUMBER_ID"],
                                   os.environ.get("WHATSAPP_APP_SECRET"))
        # Optional: missed-dose alerts ALSO go to Telegram, so a WhatsApp
        # outage can't hide them. Set TELEGRAM_BOT_TOKEN to enable.
        if os.environ.get("TELEGRAM_BOT_TOKEN"):
            alert_channel = TelegramChannel(os.environ["TELEGRAM_BOT_TOKEN"])
    elif os.environ.get("TELEGRAM_BOT_TOKEN"):
        channel = TelegramChannel(os.environ["TELEGRAM_BOT_TOKEN"])
    else:
        raise SystemExit("Set WHATSAPP_TOKEN (+ ids) or TELEGRAM_BOT_TOKEN in .env")
    if os.environ.get("OPENROUTER_API_KEY"):
        model = OpenRouterModel(os.environ["OPENROUTER_API_KEY"],
                                os.environ.get("OPENROUTER_MODEL", "google/gemini-3.1-flash-lite"))
    elif os.environ.get("GEMINI_API_KEY"):
        model = GeminiModel(os.environ["GEMINI_API_KEY"])
    else:
        model = FakeModel()
    voice = GroqWhisper(os.environ["GROQ_API_KEY"]) if os.environ.get("GROQ_API_KEY") else FakeWhisper()
    dad = os.environ["DAD_CHAT_ID"]
    gps = [os.environ["GP1_CHAT_ID"], os.environ["GP2_CHAT_ID"]]
    # Optional display names: NAMES="GP1=Grandma,GP2=Grandpa" in .env
    names = dict(p.split("=", 1) for p in os.environ.get("NAMES", "").split(",") if "=" in p)
    # Optional free TTS voice notes (pip install gtts, no API key needed)
    tts = None
    if os.environ.get("ENABLE_TTS", "1") != "0":
        try:
            from .brain import GTTSVoice
            tts = GTTSVoice()
        except Exception:
            tts = None
    return MedCheckAgent(Store("medcheck.db"), channel, model, voice, Clock(), dad, gps,
                         alert_channel=alert_channel, names=names, tts=tts), channel

def live():
    from .webhook import serve
    agent, channel = build_live()
    # The timer thread and the message-listener thread share one SQLite
    # connection, so every agent entry point runs under one lock.
    _lock = threading.RLock()
    def _locked(fn):
        def wrapper(*a, **k):
            with _lock:
                return fn(*a, **k)
        return wrapper
    for _name in ("tick", "handle_message", "handle_button", "sunday_report", "daily_heartbeat"):
        setattr(agent, _name, _locked(getattr(agent, _name)))
    def ticker():
        last_report = None
        last_heartbeat = None
        while True:
            agent.tick()
            n = datetime.now()
            if n.weekday() == 6 and n.hour == 19 and last_report != n.date():
                agent.sunday_report(); last_report = n.date()
            if n.hour == 21 and last_heartbeat != n.date():
                agent.daily_heartbeat(); last_heartbeat = n.date()
            time.sleep(30)
    threading.Thread(target=ticker, daemon=True).start()
    from .channel import TelegramChannel
    if isinstance(channel, TelegramChannel):
        print("MedCheck live on Telegram (polling). Ctrl+C to stop.")
        while True:
            try:
                channel.poll_once(agent)
            except KeyboardInterrupt:
                raise
            except Exception as e:
                print("poll error:", e); time.sleep(5)
    print("MedCheck live on :8080 (webhook). Point Meta's callback URL here.")
    serve(agent, channel, os.environ.get("WHATSAPP_VERIFY_TOKEN", "medcheck-verify"))

def demo():
    from .clock import FakeClock
    from .store import Store
    from .agent import MedCheckAgent
    from .channel import FakeChannel
    from .brain import FakeModel, FakeWhisper
    clock = FakeClock(datetime(2026, 12, 8, 7, 59))
    ch = FakeChannel()
    agent = MedCheckAgent(Store(), ch, FakeModel(), FakeWhisper({"vn1": "took it"}), clock,
                          dad_id="DAD", gp_ids=["GP1", "GP2"],
                          names={"GP1": "Grandma", "GP2": "Grandpa"})
    store = agent.store
    store.add_medicine("Crocin", "500mg", ["8:00 AM", "8:00 PM"], "GP1", 10)
    store.add_medicine("Amlodipine", "5mg", ["9:00 AM"], "GP2", 30)

    def show(tag):
        print("\n== %s ==" % tag)
        for m in ch.sent:
            btns = (" " + str(m["buttons"])) if m.get("buttons") else ""
            print("  -> %-4s [%s] %s%s" % (m["to"], m["kind"], m["text"], btns))
        ch.sent.clear()

    clock.advance(minutes=1); agent.tick(); show("8:00 AM - check-in fires")
    agent.handle_button("GP1", "Yes"); show("GP1 taps Yes (stock 10 -> 9, refill alert: 9/2 = 4.5 days)")
    clock.advance(minutes=60); agent.tick(); show("9:00 AM - GP2 check-in")
    agent.handle_message("GP2", text="later"); show("Grandpa says 'later' - snoozed 15 min")
    clock.advance(minutes=16); agent.tick(); show("9:16 - snooze reminder")
    clock.advance(minutes=15); agent.tick(); show("9:31 - silence, one nudge")
    clock.advance(minutes=16); agent.tick(); show("9:47 - still silent, dad alerted")
    agent.handle_message("DAD", text="added 2 strips of Crocin"); show("dad restocks by text (read-back first)")
    agent.handle_message("DAD", text="yes"); show("dad confirms")
    agent.handle_message("GP2", text="can she take two?"); show("medical question refused + dad told")
    agent.sunday_report(); show("Sunday 7 PM report")
    print("\nDemo done. Events in DB:", len(store.events()))

if __name__ == "__main__":
    if "--live" in sys.argv:
        live()
    else:
        demo()
