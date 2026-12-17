"""Channel interface + WhatsApp Cloud API (primary) + Telegram (fallback) +
FakeChannel (tests/demos)."""
import hashlib, hmac, json

class Channel:
    def send_text(self, chat_id, text, buttons=None):
        raise NotImplementedError
    def send_voice_note(self, chat_id, text, audio_path=None):
        raise NotImplementedError
    def download_media(self, media_id, dest_path):
        raise NotImplementedError


class FakeChannel(Channel):
    def __init__(self):
        self.sent = []
    def send_text(self, chat_id, text, buttons=None):
        self.sent.append({"to": chat_id, "kind": "text", "text": text, "buttons": buttons or []})
    def send_voice_note(self, chat_id, text, audio_path=None):
        self.sent.append({"to": chat_id, "kind": "voice", "text": text, "audio": audio_path})
    def download_media(self, media_id, dest_path):
        with open(dest_path, "w") as f:
            f.write("fake-media:%s" % media_id)
        return dest_path
    def last_to(self, chat_id):
        msgs = [m for m in self.sent if m["to"] == chat_id]
        return msgs[-1] if msgs else None


class WhatsAppCloudAPI(Channel):
    """Primary channel: Meta WhatsApp Cloud API.
    Env: WHATSAPP_TOKEN (permanent token), WHATSAPP_PHONE_NUMBER_ID,
         WHATSAPP_VERIFY_TOKEN (you choose it), WHATSAPP_APP_SECRET.
    Interactive Yes/No are native reply buttons. Voice notes arrive as media
    ids and are downloaded via the media endpoint."""
    BASE = "https://graph.facebook.com/v21.0"

    def __init__(self, token, phone_number_id, app_secret=None):
        self.token = token
        self.phone_number_id = phone_number_id
        self.app_secret = app_secret

    def _post(self, path, payload):
        import urllib.request
        req = urllib.request.Request(
            "%s/%s" % (self.BASE, path),
            data=json.dumps(payload).encode(),
            headers={"Authorization": "Bearer %s" % self.token,
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read().decode())

    def _get(self, url):
        import urllib.request
        req = urllib.request.Request(url, headers={"Authorization": "Bearer %s" % self.token})
        with urllib.request.urlopen(req) as r:
            return r.read()

    def send_text(self, chat_id, text, buttons=None):
        if buttons:
            payload = {
                "messaging_product": "whatsapp", "to": chat_id, "type": "interactive",
                "interactive": {"type": "button",
                                "body": {"text": text},
                                "action": {"buttons": [
                                    {"type": "reply", "reply": {"id": b.lower(), "title": b}}
                                    for b in buttons[:3]]}}}
        else:
            payload = {"messaging_product": "whatsapp", "to": chat_id,
                       "type": "text", "text": {"body": text}}
        return self._post("%s/messages" % self.phone_number_id, payload)

    def upload_media(self, file_path, mime_type="audio/mpeg"):
        boundary = "----medcheck"
        with open(file_path, "rb") as f:
            data = f.read()
        body = b"\r\n".join([
            ("--" + boundary).encode(),
            b'Content-Disposition: form-data; name="messaging_product"',
            b"", b"whatsapp",
            ("--" + boundary).encode(),
            b'Content-Disposition: form-data; name="type"',
            b"", mime_type.encode(),
            ("--" + boundary).encode(),
            ('Content-Disposition: form-data; name="file"; filename="nudge.mp3"').encode(),
            ("Content-Type: " + mime_type).encode(),
            b"", data,
            ("--" + boundary + "--").encode(), b""])
        import urllib.request
        req = urllib.request.Request(
            "%s/%s/media" % (self.BASE, self.phone_number_id), data=body,
            headers={"Authorization": "Bearer %s" % self.token,
                     "Content-Type": "multipart/form-data; boundary=%s" % boundary})
        with urllib.request.urlopen(req) as r:
            return json.loads(r.read().decode())["id"]

    def send_voice_note(self, chat_id, text, audio_path=None):
        if audio_path:
            media_id = self.upload_media(audio_path)
            return self._post("%s/messages" % self.phone_number_id,
                              {"messaging_product": "whatsapp", "to": chat_id,
                               "type": "audio", "audio": {"id": media_id}})
        # No TTS available: send as a clearly-marked voice-style text.
        return self.send_text(chat_id, "\U0001F50A " + text)

    def download_media(self, media_id, dest_path):
        meta = self._post  # placeholder to keep linters calm
        import urllib.request
        req = urllib.request.Request("%s/%s" % (self.BASE, media_id),
                                     headers={"Authorization": "Bearer %s" % self.token})
        with urllib.request.urlopen(req) as r:
            url = json.loads(r.read().decode())["url"]
        data = self._get(url)
        with open(dest_path, "wb") as f:
            f.write(data)
        return dest_path

    def verify_signature(self, body_bytes, header_signature):
        """X-Hub-Signature-256 check for the webhook receiver."""
        if not self.app_secret:
            return False
        mac = hmac.new(self.app_secret.encode(), body_bytes, hashlib.sha256).hexdigest()
        return hmac.compare_digest("sha256=%s" % mac, header_signature or "")

    @staticmethod
    def parse_webhook(payload):
        """Normalize one inbound webhook payload into simple events:
        {chat_id, kind: text|button|voice|image, text, media_id, button}"""
        out = []
        try:
            for change in payload.get("entry", [{}])[0].get("changes", []):
                for msg in change.get("value", {}).get("messages", []):
                    chat_id = msg.get("from")
                    mtype = msg.get("type")
                    if mtype == "text":
                        out.append({"chat_id": chat_id, "kind": "text",
                                    "text": msg["text"].get("body", "")})
                    elif mtype == "interactive":
                        reply = msg["interactive"].get("button_reply", {})
                        out.append({"chat_id": chat_id, "kind": "button",
                                    "button": reply.get("title", "")})
                    elif mtype in ("audio", "voice"):
                        out.append({"chat_id": chat_id, "kind": "voice",
                                    "media_id": msg.get(mtype, {}).get("id")})
                    elif mtype == "image":
                        out.append({"chat_id": chat_id, "kind": "image",
                                    "media_id": msg.get("image", {}).get("id")})
        except (KeyError, IndexError, TypeError):
            pass
        return out


class TelegramChannel(Channel):
    """Telegram Bot API over plain HTTPS (stdlib only, no extra packages).
    Env: TELEGRAM_BOT_TOKEN. Sends text/buttons/voice and long-polls for replies."""
    def __init__(self, token):
        self.token = token
        self.base = "https://api.telegram.org/bot%s/" % token
        self.offset = 0

    def _call(self, method, params=None, files=None, timeout=40):
        import json, urllib.request, uuid
        url = self.base + method
        if files:
            b = uuid.uuid4().hex
            body = b""
            for k, v in (params or {}).items():
                body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (b, k, v)).encode()
            for k, (fn, data) in files.items():
                body += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n\r\n" % (b, k, fn)).encode() + data + b"\r\n"
            body += ("--%s--\r\n" % b).encode()
            req = urllib.request.Request(url, data=body, headers={"Content-Type": "multipart/form-data; boundary=" + b})
        else:
            req = urllib.request.Request(url, data=json.dumps(params or {}).encode(),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)

    def send_text(self, chat_id, text, buttons=None):
        import json
        params = {"chat_id": chat_id, "text": text}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[
                {"text": b, "callback_data": b} for b in buttons[:3]]]}
        self._call("sendMessage", params)

    def send_voice_note(self, chat_id, text, audio_path=None):
        if audio_path:
            with open(audio_path, "rb") as f:
                self._call("sendVoice", {"chat_id": chat_id},
                           files={"voice": ("nudge.mp3", f.read())})
        else:
            self.send_text(chat_id, "\U0001F50A " + text)

    def download_media(self, media_id, dest_path):
        import urllib.request
        info = self._call("getFile", {"file_id": media_id})["result"]
        url = "https://api.telegram.org/file/bot%s/%s" % (self.token, info["file_path"])
        with urllib.request.urlopen(url, timeout=60) as r, open(dest_path, "wb") as f:
            f.write(r.read())
        return dest_path

    def poll_once(self, agent, media_dir="medcheck-media", timeout=30):
        """One long-poll round; feeds updates to the agent. Returns update count."""
        import os
        os.makedirs(media_dir, exist_ok=True)
        res = self._call("getUpdates", {"offset": self.offset, "timeout": timeout},
                         timeout=timeout + 10).get("result", [])
        for u in res:
            self.offset = u["update_id"] + 1
            if "callback_query" in u:
                cq = u["callback_query"]
                try:
                    self._call("answerCallbackQuery", {"callback_query_id": cq["id"]})
                except Exception:
                    pass
                chat = (cq.get("message") or {}).get("chat", {}).get("id", cq["from"]["id"])
                agent.handle_button(str(chat), cq.get("data", ""))
                continue
            m = u.get("message")
            if not m:
                continue
            cid = str(m["chat"]["id"])
            if "voice" in m or "audio" in m:
                fid = (m.get("voice") or m.get("audio"))["file_id"]
                path = os.path.join(media_dir, fid[:20] + ".ogg")
                self.download_media(fid, path)
                agent.handle_message(cid, voice_ref=path)
            elif "photo" in m:
                fid = m["photo"][-1]["file_id"]
                path = os.path.join(media_dir, fid[:20] + ".jpg")
                self.download_media(fid, path)
                agent.handle_message(cid, photo_ref=path)
            elif "text" in m:
                agent.handle_message(cid, text=m["text"])
        return len(res)
