# MedCheck — Family Medication Agent

Grandparents tap Yes/No. Dad only sees missed-dose alerts, refill alerts and a
Sunday report. The agent never gives medical advice.

![How MedCheck works](medcheck-overview.png)

![Simulator: Grandma, Grandpa and Dad's phones](medcheck-whatsapp-screen.png)

*Class presentation page: open `sim/present.html` in any browser (no server needed).*

## 1. Run the demo right now (no keys needed)

```
python3 -m medcheck
```

Shows the whole day with fake WhatsApp messages: check-in, Yes tap, refill
alert, silence nudge, dad alert, restock read-back, medical-question refusal,
Sunday report.

## 2. Run the evals

```
python3 evals/run_evals.py
```

9 test groups from `evals.md`, each 5 runs. Current status: 9/9 green.

## 3. Go live on WhatsApp (primary)

You need: a free Meta developer account + app with the WhatsApp product
(developers.facebook.com). Meta gives a free test number; add your family's
numbers as test recipients there.

1. `pip install -r requirements.txt` (only needed for live mode)
2. Copy `.env.example` to `.env` and fill in:
   - `WHATSAPP_TOKEN` — from Meta API Setup (temporary token expires in 24h;
     create a permanent one via a system user before relying on it)
   - `WHATSAPP_PHONE_NUMBER_ID` — same page
   - `WHATSAPP_APP_SECRET` — app settings, for webhook signature checks
   - `WHATSAPP_VERIFY_TOKEN` — any string you choose; paste the same into Meta
   - `DAD_CHAT_ID`, `GP1_CHAT_ID`, `GP2_CHAT_ID` — WhatsApp numbers in
     international format, e.g. 919876543210
   - `OPENROUTER_API_KEY` (LLM + vision; or `GEMINI_API_KEY` directly),
     `OPENROUTER_MODEL` (default `google/gemini-3.1-flash-lite`)
   - `GROQ_API_KEY` — optional, only for voice notes (Whisper)
3. Run `python3 -m medcheck --live` on something always-on (a free VM, or
   GitHub Actions + a tunnel for the webhook).
4. In Meta's app dashboard, set the webhook callback URL to your server and
   the verify token from step 2.

## 4. Telegram fallback (2 minutes, no Facebook)

1. Message @BotFather on Telegram, `/newbot`, copy the token.
2. In `.env`, leave the WHATSAPP_* vars empty and set `TELEGRAM_BOT_TOKEN`.
3. Dad and grandparents message the bot once; get chat IDs via @userinfobot.
4. `python3 -m medcheck --live` (uses Telegram long polling when only
   `TELEGRAM_BOT_TOKEN` is set; otherwise the WhatsApp webhook server runs).

## Architecture (what is AI and what is code)

AI does only three jobs: label a free-text/voice reply (taken, partial,
snoozed, missed, unclear), read a strip photo (name + count), and transcribe
voice notes (Whisper). Everything else is plain code.

| Step | Type | File |
|------|------|------|
| Dose-time alarm | CODE (tick every minute) | `medcheck/agent.py` `tick()` |
| Read what's due, group same-time doses | CODE | `agent.py`, `store.py` (SQLite) |
| Check-in text | CODE (fixed template) | `brain.py` `write_message` |
| Send with Yes/No buttons | CODE (API) | `medcheck/channel.py` |
| Understand a typed/voice reply | AI (button taps skip this) | `brain.py` `parse_reply` + Whisper |
| Medical-question / edit / restock detection | CODE (keyword rules) | `brain.py` |
| Log + stock -1, refill at <5 days | CODE | `agent.py`, `store.py` |
| 30-min nudge -> Dad alert 15 min later | CODE | `agent.py` `tick()` |
| Strip photo read | AI (vision) | `brain.py` `read_strip_photo` |
| Restock / edit read-back, Dad's Yes | CODE | `agent.py` |
| New-medicine flag (Prescription Guard) | CODE (registry check) | `agent.py` |
| Sunday report, 9 PM heartbeat | CODE | `agent.py` |

The LLM is swappable: `FakeModel` (deterministic, used by evals),
`OpenRouterModel` (default live) and `GeminiModel` share one interface.
Channels too: `WhatsAppCloudAPI` (primary), `TelegramChannel` (fallback),
`FakeChannel` (tests). A local WhatsApp-style simulator is in `sim/`
(`python sim/server.py`, then open http://localhost:8090).

## Known limitations

- Never run against real WhatsApp yet; tested with fakes and the simulator.
- WhatsApp 24-hour rule: reminders outside the window need an approved
  message template. The code currently sends free-form/interactive messages
  only, so such reminders would be rejected by Meta until templates are added.
- Dad's "add" command assigns to the first grandparent; use `seed_registry.py`.
- Photo pill counts can be off by one; Dad's read-back is the safeguard.
- Data is one local SQLite file (`medcheck.db`) with no automatic backup.

## Hard rules (never violated, enforced in code + evals)

- No medical advice, ever. Medical question -> "ask the doctor" + dad alert.
- Registry and stock change only after dad's read-back confirmation.
- Grandparents can never edit.
- Ambiguous replies are never guessed: exact words logged, one clarifying
  question, then escalate.
- Missing data -> "I don't know".

## What's new in v3 (friendliness pass)

- Names instead of chat IDs: set `NAMES="GP1=Grandma,GP2=Grandpa"` in .env and
  every greeting and alert uses the real name.
- First-time onboarding: dad's first message gets a plain-words 3-step guide.
- Anyone can send "help" or "menu": grandparents get a two-line how-to, dad
  gets the full command list. Dad can also send "report" or "stock" anytime.
- Snooze: a grandparent saying "later" gets "No problem - I'll remind you in
  15 minutes" and a re-ping 15 minutes later.
- Every Yes gets a warm close: "Thank you, Grandma! See you at 8:00 PM for the
  next one."
- Daily heartbeat at 9 PM to dad ("I'm up and watching, 2 taken, 0 missed") -
  if it ever stops, the bot is down.
- Quiet hours (default 10 PM-7 AM) hold non-urgent messages; dose reminders
  and safety alerts always go through.
- Backup alerts: set both WHATSAPP_TOKEN and TELEGRAM_BOT_TOKEN and every
  missed-dose/medical alert goes to BOTH channels.
- Optional real voice notes: `pip install gtts` (free, no key) renders nudges
  as actual audio instead of voice-style text. Set ENABLE_TTS=0 to disable.
- Mock chat screenshots (medcheck-mock-grandma.png, medcheck-mock-dad.png)
  show a real scripted day from the demo.
