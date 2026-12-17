import json, sqlite3

class Store:
    def __init__(self, path=":memory:"):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        c = self.db.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS medicines (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, dose TEXT, times TEXT, person TEXT, stock INTEGER, refill_alerted INTEGER DEFAULT 0)")
        c.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, medicine TEXT, person TEXT, kind TEXT, detail TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS pending_doses (id INTEGER PRIMARY KEY AUTOINCREMENT, medicine_id INTEGER, person TEXT, scheduled_ts TEXT, sent_ts TEXT, status TEXT, nudge_ts TEXT)")
        c.execute("CREATE TABLE IF NOT EXISTS pending_confirmations (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, payload TEXT, created_ts TEXT)")
        self.db.commit()

    def add_medicine(self, name, dose, times, person, stock):
        cur = self.db.cursor()
        cur.execute("INSERT INTO medicines (name, dose, times, person, stock) VALUES (?,?,?,?,?)",
                    (name, dose, json.dumps(times), person, stock))
        self.db.commit()
        return cur.lastrowid

    def list_medicines(self):
        out = []
        for r in self.db.execute("SELECT * FROM medicines").fetchall():
            d = dict(r); d["times"] = json.loads(d["times"]); out.append(d)
        return out

    def find_medicine(self, name):
        for m in self.list_medicines():
            if m["name"].lower() == (name or "").lower():
                return m
        return None

    def set_stock(self, mid, stock):
        self.db.execute("UPDATE medicines SET stock=? WHERE id=?", (stock, mid)); self.db.commit()

    def set_refill_alerted(self, mid, val):
        self.db.execute("UPDATE medicines SET refill_alerted=? WHERE id=?", (val, mid)); self.db.commit()

    def log(self, ts, medicine, person, kind, detail=""):
        self.db.execute("INSERT INTO events (ts, medicine, person, kind, detail) VALUES (?,?,?,?,?)",
                        (ts.isoformat(), medicine, person, kind, detail)); self.db.commit()

    def events(self, kind=None):
        if kind:
            cur = self.db.execute("SELECT * FROM events WHERE kind=? ORDER BY id", (kind,))
        else:
            cur = self.db.execute("SELECT * FROM events ORDER BY id")
        return [dict(r) for r in cur.fetchall()]

    def add_pending_dose(self, mid, person, scheduled_ts, sent_ts):
        cur = self.db.cursor()
        cur.execute("INSERT INTO pending_doses (medicine_id, person, scheduled_ts, sent_ts, status) VALUES (?,?,?,?,?)",
                    (mid, person, scheduled_ts.isoformat(), sent_ts.isoformat(), "sent"))
        self.db.commit(); return cur.lastrowid

    def open_doses(self, person=None):
        q = "SELECT * FROM pending_doses WHERE status IN ('sent','nudged','snoozed')"
        args = ()
        if person:
            q += " AND person=?"; args = (person,)
        return [dict(r) for r in self.db.execute(q, args).fetchall()]

    def set_dose_status(self, did, status, nudge_ts=None):
        if nudge_ts:
            self.db.execute("UPDATE pending_doses SET status=?, nudge_ts=? WHERE id=?", (status, nudge_ts.isoformat(), did))
        else:
            self.db.execute("UPDATE pending_doses SET status=? WHERE id=?", (status, did))
        self.db.commit()

    def dose_exists(self, mid, scheduled_ts):
        cur = self.db.execute("SELECT COUNT(*) c FROM pending_doses WHERE medicine_id=? AND scheduled_ts=?",
                              (mid, scheduled_ts.isoformat()))
        return cur.fetchone()["c"] > 0

    def add_confirmation(self, kind, payload, created_ts):
        cur = self.db.cursor()
        cur.execute("INSERT INTO pending_confirmations (kind, payload, created_ts) VALUES (?,?,?)",
                    (kind, json.dumps(payload), created_ts.isoformat()))
        self.db.commit(); return cur.lastrowid

    def pending_confirmations(self):
        return [dict(r) for r in self.db.execute("SELECT * FROM pending_confirmations ORDER BY id").fetchall()]

    def clear_confirmation(self, cid):
        self.db.execute("DELETE FROM pending_confirmations WHERE id=?", (cid,)); self.db.commit()
