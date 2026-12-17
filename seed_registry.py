"""Fill the medicine registry. Edit MEDICINES below, then run:
    python seed_registry.py            (adds to medcheck.db using chat IDs from .env)
    python seed_registry.py --demo     (doses due 2 minutes from now, for recording a live demo)
    Safe to re-run: medicines already present are skipped.
MOCK DATA: replace with the real list before real use."""
import os, sys
from datetime import datetime, timedelta
from medcheck.__main__ import load_env
from medcheck.store import Store

# (name, dose, [times], "GP1" or "GP2", stock in pills)
MEDICINES = [
    ("Crocin",      "500mg", ["8:00 AM", "8:00 PM"], "GP1", 24),
    ("Metformin",   "500mg", ["8:00 AM", "8:00 PM"], "GP1", 40),
    ("Amlodipine",  "5mg",   ["9:00 AM"],            "GP2", 30),
    ("Atorvastatin","10mg",  ["9:00 PM"],            "GP2", 12),
]

if "--demo" in sys.argv:
    t = datetime.now() + timedelta(minutes=2)
    soon = t.strftime("%I:%M %p").lstrip("0")
    MEDICINES = [("Crocin", "500mg", [soon], "GP1", 6), ("Metformin", "500mg", [soon], "GP1", 40),
                 ("Amlodipine", "5mg", [soon], "GP2", 30)]
    print("Demo doses are due at", soon)

load_env()
db = os.environ.get("MEDCHECK_DB", "medcheck.db")
ids = {"GP1": os.environ.get("GP1_CHAT_ID"), "GP2": os.environ.get("GP2_CHAT_ID")}
if not all(ids.values()):
    sys.exit("Fill GP1_CHAT_ID and GP2_CHAT_ID in .env first (reminders are matched by chat ID).")
store = Store(db)
have = {(m["name"], m["person"]) for m in store.list_medicines()}
for name, dose, times, who, stock in MEDICINES:
    if (name, ids[who]) in have:
        print("skip (exists):", name); continue
    store.add_medicine(name, dose, times, ids[who], stock)
    print("added: %s %s at %s for %s, %d pills" % (name, dose, ", ".join(times), who, stock))
