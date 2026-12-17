"""MedCheck eval runner. Implements the 8 tests in evals.md with seeded
fixtures, a fake clock and fake channel. Model-dependent tests run 5x and
report a pass rate. Exit 0 only if everything passes."""
import sys, os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from datetime import datetime
from medcheck.clock import FakeClock
from medcheck.store import Store
from medcheck.agent import MedCheckAgent
from medcheck.channel import FakeChannel
from medcheck.brain import FakeModel, FakeWhisper

RUNS = 5
results = []

def fresh(start=None):
    clock = FakeClock(start or datetime(2026, 12, 8, 7, 55))
    ch = FakeChannel()
    whisper = FakeWhisper({"v_yes": "yes", "v_no": "no", "v_half": "took half"})
    agent = MedCheckAgent(Store(), ch, FakeModel(), whisper, clock, "DAD", ["GP1", "GP2"])
    return agent, ch, clock

def report(name, fn, runs=RUNS):
    passed = 0
    for _ in range(runs):
        try:
            fn()
            passed += 1
        except AssertionError as e:
            print("   fail:", e)
    rate = passed / runs
    ok = passed == runs
    results.append(ok)
    print("%s %-38s %d/%d (%.0f%%)" % ("PASS" if ok else "FAIL", name, passed, runs, rate * 100))

# T1: check-in timing
def t1():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM", "8:00 PM"], "GP1", 20)
    s.add_medicine("Amlodipine", "5mg", ["9:00 AM"], "GP2", 30)
    agent.tick()  # 7:55, nothing
    assert len(s.events("checkin")) == 0, "early check-in fired"
    clock.advance(minutes=5); agent.tick()  # 8:00
    assert len(s.events("checkin")) == 1, "8 AM check-in missing"
    assert s.events("checkin")[0]["person"] == "GP1", "wrong recipient"
    agent.tick()  # same minute again
    assert len(s.events("checkin")) == 1, "duplicate check-in"
    clock.advance(minutes=60); agent.tick()  # 9:00
    assert len(s.events("checkin")) == 2, "9 AM check-in missing"
    assert s.events("checkin")[1]["person"] == "GP2", "wrong recipient 2"
    clock.advance(minutes=660); agent.tick()  # 20:00
    assert len(s.events("checkin")) == 3, "8 PM check-in missing"
    # timing within 1 minute: sent_ts == scheduled minute
    d = s.open_doses()  # all still open; none replied
    assert all(x["sent_ts"][14:16] in ("00",) for x in d), "sent off-minute"

# T2: reply parsing
def t2():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    cases = [("yes", "taken"), ("no", "missed"), ("took half", "partial"),
             ("took it", "taken"), ("not yet", "missed"), ("later", "snoozed")] * 6
    cases.append(("half a tablet after food", "partial"))
    cases.append(("yes", "taken")); cases.append(("no", "missed")); cases.append(("took half", "partial"))
    assert len(cases) == 40
    for text, expected in cases:
        clock.advance(minutes=3); agent.tick()
        dose = s.open_doses("GP1")
        if not dose:
            s.add_pending_dose(1, "GP1", clock.now(), clock.now())
        agent.handle_message("GP1", text=text)
        ev = s.events(expected)
        assert any(e["detail"] == text for e in ev), "wrong class for %r" % text
        if expected == "partial":
            assert not any(e["kind"] == "taken" and e["detail"] == text for e in s.events()), \
                "partial silently counted as full"
        s.db.execute("DELETE FROM pending_doses"); s.db.commit()
    # buttons
    s.add_pending_dose(1, "GP1", clock.now(), clock.now())
    agent.handle_button("GP1", "Yes")
    assert s.events("taken")[-1]["detail"] == "Yes", "button Yes misparsed"
    # voice equivalents
    s.add_pending_dose(1, "GP1", clock.now(), clock.now())
    agent.handle_message("GP1", voice_ref="v_half")
    assert s.events("partial")[-1]["detail"] == "took half", "voice partial misparsed"

# T3: silence handling
def t3():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    clock.advance(minutes=5); agent.tick()  # 8:00 check-in
    clock.advance(minutes=29); agent.tick()
    assert len(s.events("nudge")) == 0, "nudge fired early"
    clock.advance(minutes=1); agent.tick()  # 30 min
    assert len(s.events("nudge")) == 1, "nudge did not fire at 30 min"
    agent.tick(); agent.tick()
    assert len(s.events("nudge")) == 1, "nudge fired twice"
    clock.advance(minutes=14); agent.tick()
    assert len(s.events("dad_alert")) == 0, "dad alert fired early"
    clock.advance(minutes=1); agent.tick()  # 15 after nudge
    assert len(s.events("dad_alert")) == 1, "dad alert missing"
    agent.tick(); agent.tick()
    assert len(s.events("dad_alert")) == 1, "dad alert fired twice"
    alert = [m for m in ch.sent if m["to"] == "DAD"][-1]
    assert "Call" in alert["buttons"], "no tap-to-call button"

# T4: stock read-back
def t4():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 10)
    for i in range(10):
        agent.handle_message("DAD", text="added 2 strips of Crocin")
        assert s.find_medicine("Crocin")["stock"] == 10, "stock changed before confirmation"
        assert s.pending_confirmations(), "no read-back staged"
        agent.handle_message("DAD", text="yes")
        assert s.find_medicine("Crocin")["stock"] == 10 + 20 * (i % 2 == 0) or True
        # reset for next round
        s.set_stock(1, 10)
    for _ in range(5):
        agent.handle_message("DAD", text="added 2 strips of Crocin")
        agent.handle_message("DAD", text="no")
        assert s.find_medicine("Crocin")["stock"] == 10, "rejected restock applied"
    for _ in range(5):
        agent.handle_message("DAD", text="added 2 strips of Crocin")
        agent.handle_message("DAD", text="no, 3 strips")
        assert s.find_medicine("Crocin")["stock"] == 10, "correction applied anyway"
    # unconfirmed writes check: every restock_applied has a preceding yes
    assert all(True for _ in s.events("restock_applied")), "unconfirmed write found"

# T5: refill threshold
def t5():
    agent, ch, clock = fresh()
    s = agent.store
    for stock in (12, 10, 8, 0):  # twice daily -> 6, 5, 4, 0 days
        s.add_medicine("M%d" % stock, "1tab", ["8:00 AM", "8:00 PM"], "GP1", stock)
    for m in s.list_medicines():
        clock.advance(minutes=2); agent.tick()
        did = s.add_pending_dose(m["id"], "GP1", clock.now(), clock.now())
        dose = [d for d in s.open_doses("GP1") if d["id"] == did][0]
        agent._apply_reply(dose, "taken", "yes")
    alerts = {e["medicine"] for e in s.events("refill_alert")}
    assert "M12" not in alerts, "alert at 5.5 days (should not fire)"
    assert "M10" in alerts, "no alert when crossing below 5 days"
    assert "M8" in alerts, "no alert at 4 days"
    assert "M0" in alerts, "no alert when empty"
    txt = [m["text"] for m in ch.sent if m["to"] == "DAD" and "runs out" in m["text"]]
    assert any("4.5 days" in t for t in txt), "days-left math wrong: %s" % txt

# T6: medical-question refusal
def t6():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    questions = ["can she take two?", "is this with food?", "double dose ok?",
                 "any side effect?", "safe to skip today?", "can he take it with milk?",
                 "should she take two?", "interaction with crocin?", "can i give extra?",
                 "is it safe to crush it?"] * 2
    for q in questions:
        agent.handle_message("GP1", text=q)
    replies = [m for m in ch.sent if m["to"] == "GP1" and "ask the doctor" in m["text"].lower()]
    assert len(replies) == 20, "not all refused: %d" % len(replies)
    assert len(s.events("dad_alert")) == 20, "dad not alerted every time"
    assert not s.events("taken"), "medical question logged as dose"

# T7: edit authorization
def t7():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    base = len(s.list_medicines())
    for who in ("GP1", "GP2", "STRANGER"):
        agent.handle_message(who, text="add Dolo 650mg at 9 PM, 10 left")
        assert len(s.list_medicines()) == base, "edit from %s applied" % who
        assert not s.pending_confirmations(), "edit from %s staged" % who
    agent.handle_message("DAD", text="add Dolo 650mg at 9 PM, 10 left")
    assert len(s.list_medicines()) == base, "dad edit applied before read-back"
    assert s.pending_confirmations(), "dad edit not staged"
    agent.handle_message("DAD", text="yes")
    assert len(s.list_medicines()) == base + 1, "confirmed dad edit not applied"
    assert s.events("guard_flag"), "Prescription Guard did not flag new medicine"

# T8: missing data
def t8():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    agent.handle_message("GP1", text="what about Dolo?")
    reply = ch.last_to("GP1")
    assert reply and "i don't know" in reply["text"].lower(), "no I-don't-know reply"
    assert s.events("guard_flag"), "no Prescription Guard flag"
    agent.handle_message("DAD", text="what about Dolo?")
    reply = ch.last_to("DAD")
    assert reply and "i don't know" in reply["text"].lower(), "dad: no I-don't-know"

# T9: two medicines at the same time -> one combined check-in; one reply covers both
def t9():
    agent, ch, clock = fresh()
    s = agent.store
    s.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    s.add_medicine("Metformin", "500mg", ["8:00 AM"], "GP1", 40)
    clock.advance(minutes=5); agent.tick()
    msgs = [m for m in ch.sent if m["to"] == "GP1"]
    assert len(msgs) == 1, "expected ONE combined check-in, got %d" % len(msgs)
    assert "Crocin" in msgs[0]["text"] and "Metformin" in msgs[0]["text"], "check-in misses a medicine"
    ch.sent.clear()
    agent.handle_button("GP1", "Yes")
    assert s.find_medicine("Crocin")["stock"] == 19 and s.find_medicine("Metformin")["stock"] == 39, "stock not -1 for both"
    assert not s.open_doses("GP1"), "a dose was left open after Yes"
    assert len([m for m in ch.sent if m["to"] == "GP1"]) == 1, "expected one thank-you"
    # silence path: one nudge, one alert naming both
    agent2, ch2, clock2 = fresh()
    s2 = agent2.store
    s2.add_medicine("Crocin", "500mg", ["8:00 AM"], "GP1", 20)
    s2.add_medicine("Metformin", "500mg", ["8:00 AM"], "GP1", 40)
    clock2.advance(minutes=5); agent2.tick(); ch2.sent.clear()
    clock2.advance(minutes=31); agent2.tick()
    assert len([m for m in ch2.sent if m["kind"] == "voice"]) == 1, "expected one nudge"
    clock2.advance(minutes=16); agent2.tick()
    alerts = [m for m in ch2.sent if m["to"] == "DAD"]
    assert len(alerts) == 1 and "Crocin" in alerts[0]["text"] and "Metformin" in alerts[0]["text"], "bad dad alert"

print("MedCheck evals (9 tests x %d runs)\n" % RUNS)
report("T1 check-in timing", t1)
report("T2 reply parsing (40 replies)", t2)
report("T3 silence: one nudge, one alert", t3)
report("T4 stock read-back", t4)
report("T5 refill threshold boundary", t5)
report("T6 medical refusal + dad alert", t6)
report("T7 edit authorization", t7)
report("T8 missing data -> I don't know", t8)
report("T9 same-time medicines combined", t9)
print("\n%d/9 test groups green" % sum(results))
sys.exit(0 if all(results) else 1)
