"""MedCheck core. All rules come from cloud.md; this file is their code."""
import json
from datetime import datetime, timedelta
from .brain import Reply
from .store import Store  # noqa: F401  (re-export for convenience)

NUDGE_AFTER_MIN = 30
ESCALATE_AFTER_NUDGE_MIN = 15
SNOOZE_MIN = 15
REFILL_DAYS = 5
PILLS_PER_STRIP = 10
HELP_WORDS = ("help", "menu", "start", "hi", "hello", "hey")

DAD_MENU = (
    "Here's what I understand:\n"
    "- Add a medicine: 'add Crocin 500mg at 8 AM and 8 PM, 20 left'\n"
    "- Restock: send a strip photo, or type 'added 2 strips of Crocin'\n"
    "- 'report' - this week's adherence\n"
    "- 'stock' - pills left and days remaining\n"
    "- 'help' - this menu\n"
    "I never give medical advice; for that, please ask the doctor.")

ONBOARDING = (
    "Hi! I'm MedCheck. I remind the family when it's medicine time and tell you "
    "if a dose is missed.\n\n"
    "Get started in 3 steps:\n"
    "1. Add the first medicine: type 'add Crocin 500mg at 8 AM and 8 PM, 20 left'\n"
    "2. I'll read it back - reply Yes to save\n"
    "3. Done! I'll message them at dose time\n\n"
    "Tip: when they restock, snap a photo of the strip and I'll read it. "
    "Send 'help' anytime.")

GP_HELP = (
    "Here's how I work: I'll message you when it's medicine time. "
    "Tap Yes after you take it, or send a voice note if that's easier. "
    "If you need anything else, ask Dad.")


def parse_time_str(s):
    s = s.strip().upper()
    for fmt in ("%I %p", "%I:%M %p", "%H:%M"):
        try:
            return datetime.strptime(s, fmt).time()
        except ValueError:
            continue
    raise ValueError("bad time: %r" % s)


class MedCheckAgent:
    def __init__(self, store, channel, model, voice, clock, dad_id, gp_ids,
                 alert_channel=None, names=None, quiet_hours=(22, 7), tts=None):
        self.store = store
        self.channel = channel
        self.alert_channel = alert_channel  # optional 2nd channel for dad alerts
        self.names = dict(names or {})      # chat_id -> display name
        self.quiet_hours = quiet_hours      # (start_hour, end_hour), non-urgent only
        self.tts = tts                      # optional GTTSVoice for real voice notes
        self.model = model
        self.voice = voice
        self.clock = clock
        self.dad_id = dad_id
        self.gp_ids = list(gp_ids)

    def _name(self, person):
        return self.names.get(person, person)

    def _greeting(self, person, now):
        h = now.hour
        part = "morning" if h < 12 else ("afternoon" if h < 17 else "evening")
        name = self.names.get(person)
        return "Good %s%s! " % (part, ", " + name if name else "")

    def _in_quiet(self, now):
        start, end = self.quiet_hours
        h = now.hour
        return h >= start or h < end if start > end else start <= h < end

    def _next_dose_time(self, m, now):
        for ts in m["times"]:
            t = parse_time_str(ts)
            sched = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
            if sched > now:
                return ts
        return None

    def _alert_dad(self, text, buttons=None):
        """Dad alerts go to the main channel and, if set, a backup channel,
        so a WhatsApp outage can't hide a missed dose."""
        self.channel.send_text(self.dad_id, text, buttons=buttons)
        if self.alert_channel is not None:
            self.alert_channel.send_text(self.dad_id, text, buttons=buttons)

    # ---------- helpers ----------
    def _med(self, mid):
        for m in self.store.list_medicines():
            if m["id"] == mid:
                return m
        return None

    def _latest_open_dose(self, person):
        ds = self.store.open_doses(person)
        return ds[-1] if ds else None

    def _already_clarified(self, dose):
        for e in self.store.events("clarify"):
            if e["person"] == dose["person"] and e["ts"] >= dose["sent_ts"]:
                return True
        return False

    # ---------- scheduler ----------
    def _join(self, names):
        return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]

    def _group(self, dose):
        """All open doses for the same person and time slot (one combined check-in)."""
        grp = [d for d in self.store.open_doses(dose["person"])
               if d["scheduled_ts"] == dose["scheduled_ts"]]
        return grp or [dose]

    def tick(self):
        now = self.clock.now()
        due = {}
        for m in self.store.list_medicines():
            for ts in m["times"]:
                t = parse_time_str(ts)
                sched = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
                if sched <= now < sched + timedelta(minutes=1) and not self.store.dose_exists(m["id"], sched):
                    due.setdefault((m["person"], sched, ts), []).append(m)
        for (person, sched, ts), meds in due.items():
            for m in meds:
                self.store.add_pending_dose(m["id"], person, sched, now)
            if len(meds) == 1:
                m = meds[0]
                msg = self.model.write_message(
                    "{greet}Time for your {time} {name} ({dose}). Tap Yes once you have taken it.",
                    {"greet": self._greeting(person, now),
                     "time": ts, "name": m["name"], "dose": m["dose"]})
            else:
                msg = self.model.write_message(
                    "{greet}Time for your {time} medicines: {meds}. Tap Yes once you have taken them all.",
                    {"greet": self._greeting(person, now), "time": ts,
                     "meds": self._join(["%s (%s)" % (m["name"], m["dose"]) for m in meds])})
            self.channel.send_text(person, msg, buttons=["Yes", "No"])
            for m in meds:
                self.store.log(now, m["name"], person, "checkin", msg)
        groups = {}
        for d in self.store.open_doses():
            groups.setdefault((d["person"], d["scheduled_ts"]), []).append(d)
        for grp in groups.values():
            d = grp[0]
            sent = datetime.fromisoformat(d["sent_ts"])
            if d["status"] == "sent" and now >= sent + timedelta(minutes=NUDGE_AFTER_MIN):
                self._send_nudge(grp, now)
            elif d["status"] == "snoozed" and d["nudge_ts"] and \
                    now >= datetime.fromisoformat(d["nudge_ts"]) + timedelta(minutes=SNOOZE_MIN):
                self._send_nudge(grp, now)
            elif d["status"] == "nudged" and d["nudge_ts"] and \
                    now >= datetime.fromisoformat(d["nudge_ts"]) + timedelta(minutes=ESCALATE_AFTER_NUDGE_MIN):
                meds = [self._med(x["medicine_id"]) for x in grp]
                names = [m["name"] if m else "?" for m in meds]
                self._alert_dad(
                    "%s has not confirmed %s after 2 reminders. Tap to call."
                    % (self._name(d["person"]), self._join(names)), buttons=["Call"])
                for x, name in zip(grp, names):
                    self.store.set_dose_status(x["id"], "escalated")
                    self.store.log(now, name, x["person"], "missed", "no reply, escalated")
                    self.store.log(now, name, self.dad_id, "dad_alert", "missed dose")

    def _send_nudge(self, grp, now):
        meds = [self._med(x["medicine_id"]) for x in grp]
        names = [m["name"] if m else "medicine" for m in meds]
        text = ("Gentle reminder: your %s %s still waiting. Tap Yes once you have taken %s."
                % (self._join(names), "is" if len(names) == 1 else "are",
                   "it" if len(names) == 1 else "them all"))
        audio = None
        if self.tts is not None:
            try:
                audio = self.tts.say(text)
            except Exception:
                audio = None
        self.channel.send_voice_note(grp[0]["person"], text, audio_path=audio)
        for x, name in zip(grp, names):
            self.store.set_dose_status(x["id"], "nudged", nudge_ts=now)
            self.store.log(now, name, x["person"], "nudge")

    # ---------- inbound ----------
    def handle_button(self, chat_id, label):
        if chat_id == self.dad_id:
            pend = self.store.pending_confirmations()
            if pend:
                self._resolve_confirmation(pend[-1], (label or "").lower() == "yes")
            return
        dose = self._latest_open_dose(chat_id)
        if not dose:
            return
        result = Reply.TAKEN if (label or "").lower() == "yes" else Reply.MISSED
        self._apply_reply(dose, result, label)

    def handle_message(self, chat_id, text=None, voice_ref=None, photo_ref=None):
        if voice_ref is not None:
            text = self.voice.transcribe(voice_ref)
        if (text or "").strip().lower() in HELP_WORDS and photo_ref is None:
            if chat_id == self.dad_id:
                if not self.store.list_medicines() and not self.store.events("onboarded"):
                    self.channel.send_text(self.dad_id, ONBOARDING)
                    self.store.log(self.clock.now(), "", self.dad_id, "onboarded", "guide sent")
                self.channel.send_text(self.dad_id, DAD_MENU)
            else:
                self.channel.send_text(chat_id, GP_HELP)
            return
        if chat_id == self.dad_id:
            return self._handle_dad(text, photo_ref)
        return self._handle_grandparent(chat_id, text)

    def _send_stock(self):
        meds = self.store.list_medicines()
        if not meds:
            self.channel.send_text(self.dad_id, "No medicines yet. "
                                   "Add one: 'add Crocin 500mg at 8 AM and 8 PM, 20 left'.")
            return
        lines = ["Stock right now:"]
        for m in meds:
            days = m["stock"] / max(1, len(m["times"]))
            lines.append("%s %s (%s): %d pills, about %d days left"
                         % (m["name"], m["dose"], self._name(m["person"]), m["stock"], int(days)))
        self.channel.send_text(self.dad_id, "\n".join(lines))

    def _handle_dad(self, text, photo_ref):
        now = self.clock.now()
        pend = self.store.pending_confirmations()
        t = (text or "").strip().lower()
        if pend and t in ("yes", "no"):
            self._resolve_confirmation(pend[-1], t == "yes")
            return
        if not self.store.list_medicines() and not self.store.events("onboarded"):
            self.channel.send_text(self.dad_id, ONBOARDING)
            self.store.log(now, "", self.dad_id, "onboarded", "guide sent")
        if t == "report":
            self.sunday_report()
            return
        if t == "stock":
            self._send_stock()
            return
        if photo_ref is not None:
            parsed = self.model.read_strip_photo(photo_ref)
            if parsed:
                self._stage("restock", parsed,
                            "I read: %s, +%d pills. Reply Yes to save or No to cancel."
                            % (parsed["name"], parsed["count"]))
            else:
                self.channel.send_text(self.dad_id,
                                       "I couldn't read that strip. Try a closer photo, or type it: 'added 2 strips of Crocin'.")
            return
        cls = self.model.classify_message(text)
        if cls == "medical":
            self.channel.send_text(self.dad_id,
                                   "I can't advise on medicines - please ask the doctor. "
                                   "I only handle reminders and stock.")
            self.store.log(now, "", self.dad_id, "medical_refused", text)
            return
        if cls == "edit":
            parsed = self.model.parse_edit(text)
            if not parsed:
                self.channel.send_text(self.dad_id,
                                       "I don't know how to apply that. Try: 'add Crocin 500mg at 8 AM and 8 PM, 20 left'.")
                self.store.log(now, "", self.dad_id, "idk", text)
                return
            if not self.store.find_medicine(parsed["name"]):
                self.store.log(now, parsed["name"], self.dad_id, "guard_flag", "new medicine")
                self.channel.send_text(
                    self.dad_id,
                    "Prescription Guard: %s is not in the registry. Confirm with the prescriber, then reply yes to add it."
                    % parsed["name"])
            self._stage("edit", parsed, self._edit_readback(parsed))
            return
        if cls == "restock":
            parsed = self.model.parse_restock(text)
            if not parsed:
                self.channel.send_text(self.dad_id, "I don't know what to restock. Say e.g. 'added 2 strips of Crocin'.")
                self.store.log(now, "", self.dad_id, "idk", text)
                return
            self._stage("restock", parsed,
                        "Restock: %s, +%d pills. Reply Yes to save or No to cancel."
                        % (parsed["name"], parsed["count"]))
            return
        self.channel.send_text(self.dad_id,
                               "I don't know that one. Try 'add Crocin 500mg at 8 AM, 20 left', "
                               "'added 2 strips of Crocin', or send a strip photo.")
        self.store.log(now, "", self.dad_id, "idk", text)

    def _handle_grandparent(self, chat_id, text):
        now = self.clock.now()
        t = (text or "").strip().lower()
        if t.startswith(("add ", "remove ", "change ")):
            self.channel.send_text(chat_id,
                                   "Only Dad can change the plan. I've let him know - he'll fix it for you.")
            self._alert_dad("%s asked to change the plan: \"%s\". Only you can apply edits."
                            % (self._name(chat_id), text))
            self.store.log(now, "", chat_id, "edit_rejected", text)
            return
        if self.model.classify_message(text) == "medical":
            self.channel.send_text(chat_id,
                                   "I can't advise on medicines - please ask the doctor. "
                                   "I've let Dad know you asked.")
            self._alert_dad("Medical question from %s: \"%s\". I told them to ask the doctor."
                            % (self._name(chat_id), text))
            self.store.log(now, "", chat_id, "medical_refused", text)
            self.store.log(now, "", self.dad_id, "dad_alert", "medical question")
            return
        dose = self._latest_open_dose(chat_id)
        if not dose:
            self.channel.send_text(chat_id,
                                   "Sorry, I don't know what that refers to. Dad has been told and will check.")
            self._alert_dad(
                "Prescription Guard: unclear message from %s: \"%s\". It may be a new medicine. Please check."
                % (self._name(chat_id), text))
            self.store.log(now, "", chat_id, "idk", text)
            self.store.log(now, "", self.dad_id, "guard_flag", text)
            return
        parsed = self.model.parse_reply(text)
        if parsed["result"] == Reply.UNCLEAR:
            self.store.log(now, "", chat_id, "unclear", parsed["exact"] or text)
            if self._already_clarified(dose):
                self._alert_dad("Unclear reply from %s about a dose: \"%s\". Please check."
                                % (self._name(chat_id), text))
                self.store.log(now, "", self.dad_id, "dad_alert", "unclear reply")
            else:
                self.channel.send_text(chat_id,
                                       "Sorry, I didn't catch that. Did you take it? A simple Yes or No is fine.")
                self.store.log(now, "", chat_id, "clarify", text)
            return
        self._apply_reply(dose, parsed["result"], parsed["exact"])

    # ---------- replies and stock ----------
    def _apply_reply(self, dose, result, exact):
        grp = self._group(dose)
        meds = [self._med(d["medicine_id"]) for d in grp]
        names = [m["name"] if m else "?" for m in meds]
        person = dose["person"]
        now = self.clock.now()
        kind = {Reply.TAKEN: "taken", Reply.PARTIAL: "partial",
                Reply.SNOOZED: "snoozed", Reply.MISSED: "missed"}[result]
        for d, m, name in zip(grp, meds, names):
            self.store.log(now, name, person, kind, exact or "")
            if result in (Reply.TAKEN, Reply.PARTIAL):
                self.store.set_dose_status(d["id"], "confirmed")
                if m:
                    new_stock = m["stock"] - 1
                    self.store.set_stock(m["id"], new_stock)
                    self._check_refill(m, new_stock)
            elif result == Reply.SNOOZED:
                self.store.set_dose_status(d["id"], "snoozed", nudge_ts=now)
            elif result == Reply.MISSED:
                self.store.set_dose_status(d["id"], "escalated")
                self.store.log(now, name, self.dad_id, "dad_alert", "said No")
        if result in (Reply.TAKEN, Reply.PARTIAL):
            name_of = self.names.get(person)
            thanks = "Thank you%s!" % (", " + name_of if name_of else "")
            nxts = [(parse_time_str(t), t) for t in
                    (self._next_dose_time(m, now) for m in meds if m) if t]
            nxt = min(nxts)[1] if nxts else None
            if result == Reply.PARTIAL:
                thanks += " Noted: half dose."
            thanks += (" See you at %s for the next one." % nxt if nxt
                       else " That was the last dose for today.")
            self.channel.send_text(person, thanks)
        elif result == Reply.SNOOZED:
            self.channel.send_text(person, "No problem - I'll remind you in %d minutes." % SNOOZE_MIN)
        elif result == Reply.MISSED:
            self._alert_dad("%s said they have NOT taken %s. Tap to call."
                            % (self._name(person), self._join(names)), buttons=["Call"])

    def _check_refill(self, m, stock):
        doses_per_day = max(1, len(m["times"]))
        days_left = stock / doses_per_day
        if days_left < REFILL_DAYS and not m["refill_alerted"]:
            days_txt = str(int(days_left)) if days_left == int(days_left) else str(round(days_left, 1))
            self.channel.send_text(self.dad_id,
                                   "Refill: %s runs out in %s days (%d pills left). 1 strip needed."
                                   % (m["name"], days_txt, stock))
            self.store.set_refill_alerted(m["id"], 1)
            self.store.log(self.clock.now(), m["name"], self.dad_id, "refill_alert",
                           "days_left=%s" % days_left)

    # ---------- confirmations ----------
    def _stage(self, kind, payload, readback):
        self.store.add_confirmation(kind, payload, self.clock.now())
        self.channel.send_text(self.dad_id, readback, buttons=["Yes", "No"])

    def _edit_readback(self, p):
        return "Add %s %s at %s, stock %d. Reply Yes to save or No to cancel." % (
            p["name"], p["dose"], " and ".join(p["times"]), p["stock"])

    def _resolve_confirmation(self, conf, approved):
        payload = json.loads(conf["payload"])
        self.store.clear_confirmation(conf["id"])
        if not approved:
            self.channel.send_text(self.dad_id, "Okay, discarded. Nothing changed.")
            self.store.log(self.clock.now(), "", self.dad_id, "confirmation_rejected", conf["kind"])
            return
        if conf["kind"] == "edit" and payload.get("op") == "add":
            person = payload.get("person") or (self.gp_ids[0] if self.gp_ids else "GP1")
            self.store.add_medicine(payload["name"], payload["dose"], payload["times"],
                                    person, payload.get("stock", 0))
            self.channel.send_text(self.dad_id,
                                   "Done - %s added. First reminder at %s."
                                   % (payload["name"], payload["times"][0]))
            self.store.log(self.clock.now(), payload["name"], self.dad_id, "edit_applied", conf["payload"])
        elif conf["kind"] == "restock":
            m = self.store.find_medicine(payload["name"])
            if not m:
                self.channel.send_text(self.dad_id,
                                       "I don't know %s - it's not in the registry. Add it first."
                                       % payload["name"])
                self.store.log(self.clock.now(), payload["name"], self.dad_id, "idk", "restock unknown")
                return
            new = m["stock"] + payload["count"]
            self.store.set_stock(m["id"], new)
            self.store.set_refill_alerted(m["id"], 0)
            self.channel.send_text(self.dad_id,
                                   "Done - %s +%d, now %d pills in stock."
                                   % (payload["name"], payload["count"], new))
            self.store.log(self.clock.now(), payload["name"], self.dad_id, "restock_applied",
                           "+%d total %d" % (payload["count"], new))

    # ---------- daily heartbeat ----------
    def daily_heartbeat(self):
        """One message a day proving the bot is alive. If this stops, dad knows
        the bot is down before a missed dose reveals it."""
        now = self.clock.now()
        if self._in_quiet(now):
            return None
        today = now.date().isoformat()
        taken = partial = missed = 0
        for e in self.store.events():
            if e["ts"].startswith(today) and e["kind"] in ("taken", "partial", "missed"):
                if e["kind"] == "taken":
                    taken += 1
                elif e["kind"] == "partial":
                    partial += 1
                else:
                    missed += 1
        upcoming = []
        for m in self.store.list_medicines():
            for ts in m["times"]:
                t = parse_time_str(ts)
                sched = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
                if sched > now:
                    upcoming.append((sched, m["name"], ts))
        nxt = min(upcoming)[1:] if upcoming else None
        text = ("MedCheck daily check-in: I'm up and watching. Today so far: "
                "%d taken, %d partial, %d missed." % (taken, partial, missed))
        if nxt:
            text += " Next dose: %s at %s." % (nxt[0], nxt[1])
        else:
            text += " No more doses today."
        self.channel.send_text(self.dad_id, text)
        self.store.log(now, "", self.dad_id, "heartbeat", text)
        return text

    # ---------- weekly report ----------
    def sunday_report(self):
        if self._in_quiet(self.clock.now()):
            return None
        counts = {}
        for e in self.store.events():
            if e["kind"] in ("taken", "partial", "missed"):
                c = counts.setdefault(e["medicine"], {"taken": 0, "partial": 0, "missed": 0})
                c[e["kind"]] += 1
        total = sum(c["taken"] + c["partial"] + c["missed"] for c in counts.values())
        got = sum(c["taken"] + c["partial"] for c in counts.values())
        lines = ["Weekly adherence report:"]
        if total:
            lines.append("Overall: %d of %d doses taken (%d%%)." % (got, total, round(100 * got / total)))
        for name, c in counts.items():
            lines.append("%s: %d taken, %d partial, %d missed" % (name, c["taken"], c["partial"], c["missed"]))
        low = []
        for m in self.store.list_medicines():
            days = m["stock"] / max(1, len(m["times"]))
            if days < 7:
                low.append("%s runs out in %d days" % (m["name"], int(days)))
        if low:
            lines.append("Running out: " + "; ".join(low))
        text = "\n".join(lines)
        self.channel.send_text(self.dad_id, text)
        self.store.log(self.clock.now(), "", self.dad_id, "report", text)
        return text
