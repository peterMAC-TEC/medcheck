"""WhatsApp webhook receiver (stdlib http.server). Meta verifies with GET
(hub.challenge) and posts messages with POST (X-Hub-Signature-256 checked)."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer

def make_handler(agent, channel, verify_token, media_dir="/tmp/medcheck-media"):
    import os
    os.makedirs(media_dir, exist_ok=True)

    class Handler(BaseHTTPRequestHandler):
        def _ok(self, body="ok"):
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            if q.get("hub.mode", [""])[0] == "subscribe" and \
               q.get("hub.verify_token", [""])[0] == verify_token:
                self._ok(q.get("hub.challenge", [""])[0])
            else:
                self.send_response(403); self.end_headers()

        def do_POST(self):
            n = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(n)
            sig = self.headers.get("X-Hub-Signature-256", "")
            if not channel.verify_signature(body, sig):
                self.send_response(403); self.end_headers(); return
            try:
                payload = json.loads(body.decode())
            except ValueError:
                self._ok(); return
            for ev in channel.parse_webhook(payload):
                cid = ev["chat_id"]
                if ev["kind"] == "button":
                    agent.handle_button(cid, ev.get("button", ""))
                elif ev["kind"] == "text":
                    agent.handle_message(cid, text=ev.get("text", ""))
                elif ev["kind"] == "voice":
                    path = os.path.join(media_dir, "%s.ogg" % ev["media_id"])
                    channel.download_media(ev["media_id"], path)
                    agent.handle_message(cid, voice_ref=path)
                elif ev["kind"] == "image":
                    path = os.path.join(media_dir, "%s.jpg" % ev["media_id"])
                    channel.download_media(ev["media_id"], path)
                    agent.handle_message(cid, photo_ref=path)
            self._ok()

        def log_message(self, *a):
            pass

    return Handler

def serve(agent, channel, verify_token, port=8080):
    HTTPServer(("0.0.0.0", port), make_handler(agent, channel, verify_token)).serve_forever()
