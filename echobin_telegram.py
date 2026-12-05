"""
EchoBin Telegram bot: tells the workers when a bin must be emptied.

It runs inside `python echobin_host.py live` (see the two small changes in echobin_host.py).
Python standard library only, nothing to install.

What the workers get in their Telegram group:
    FULL      a bin reached 80%: "please empty it"
    REMINDER  the bin is still full after REMIND_MINUTES (default 30), repeated until emptied
    EMPTIED   the bin dropped below 30%: "thank you"
FULL and REMINDER messages have an "I'm on it" button. When a worker presses it, the group
sees who is emptying the bin and reminders for that bin pause for 60 minutes.
Anyone in the group can also type /status to see how full every bin is right now.

Setup (once):
    1. Telegram -> chat with @BotFather -> /newbot -> copy the token.
    2. Make a group with the workers, add your bot to it, send any message in the group.
    3. In the terminal:   set ECHOBIN_TELEGRAM_BOT_TOKEN=<token>
                          python echobin_telegram.py find-chat      (prints the group's chat id)
                          set ECHOBIN_TELEGRAM_CHAT_ID=<that id>    (a group id starts with -)
                          python echobin_telegram.py test           (a test message should arrive)
    Optional: set ECHOBIN_LOCATION=Block A, ground floor bin room
              set ECHOBIN_REMIND_MINUTES=30

Never write the token in the code or upload it to GitHub.
"""
import csv
import json
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request

API_BASE = "https://api.telegram.org"
FULL_PERCENT = 80          # same as FULL_ALERT_PERCENT in the firmware
EMPTIED_PERCENT = 30       # below this a full bin counts as emptied (gap avoids flip-flopping)
STALE_SECONDS = 180        # a bin with no reading for this long is shown as "no data"
BIN_ORDER = ["glass", "metal", "plastic", "paper", "reject"]
ALERT_LOG = "telegram_alerts.csv"
LOG_HEADER = ["time", "kind", "bin", "percent", "delivered", "by"]
ACK_MINUTES = 60           # reminders pause this long after a worker presses "I'm on it"


class WorkerNotifier:
    def __init__(self, token=None, chat_id=None, location="", remind_minutes=30,
                 log_file=ALERT_LOG, api_base=API_BASE, clock=time.time, ack_minutes=ACK_MINUTES):
        self.token = token
        self.chat_id = str(chat_id) if chat_id else None
        self.location = location
        self.remind_seconds = max(1, float(remind_minutes)) * 60
        self.ack_seconds = max(0, float(ack_minutes)) * 60
        self.log_file = log_file
        self.api_base = api_base
        self.clock = clock
        self.state = {}                    # bin -> {"full_since", "last_sent", "reminders", ...}
        self.levels = {}                   # bin -> (percent, time of reading)
        self._lock = threading.Lock()
        self._outbox = queue.Queue()
        self._offset = None
        self._started = False

    # ------------------------------------------------------------ setup
    @staticmethod
    def _clean(value):
        """Remove spaces, quotes and < > that people often paste around a setting."""
        value = (value or "").strip().strip("\"'<>").strip()
        return value or None

    @classmethod
    def from_env(cls):
        token = cls._clean(os.environ.get("ECHOBIN_TELEGRAM_BOT_TOKEN"))
        if token and token.lower().startswith("bot") and ":" in token:
            token = token[3:]                      # the "bot" belongs in the URL, not the token
        return cls(
            token=token,
            chat_id=cls._clean(os.environ.get("ECHOBIN_TELEGRAM_CHAT_ID")),
            location=os.environ.get("ECHOBIN_LOCATION", ""),
            remind_minutes=os.environ.get("ECHOBIN_REMIND_MINUTES", "30") or "30",
        )

    @property
    def enabled(self):
        return bool(self.token and self.chat_id)

    def start(self):
        """Start the sender and the /status listener as background threads."""
        if not self.enabled:
            print("Telegram not configured; set ECHOBIN_TELEGRAM_BOT_TOKEN and "
                  "ECHOBIN_TELEGRAM_CHAT_ID to notify the workers.")
            return
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._sender_loop, daemon=True).start()
        threading.Thread(target=self._listen_loop, daemon=True).start()
        print("Telegram worker alerts on. Bins at or above "
              f"{FULL_PERCENT}% notify the group; /status works in the group.")

    # ------------------------------------------------- called by the host
    def update(self, bin_name, percent):
        """Feed every LEVEL / FULL reading here. Decides when to send a message."""
        now = self.clock()
        with self._lock:
            self.levels[bin_name] = (percent, now)
            st = self.state.get(bin_name)
            if percent >= FULL_PERCENT:
                if st is None:
                    self.state[bin_name] = {"full_since": now, "last_sent": now, "reminders": 0,
                                            "ack_until": 0, "claimed_by": None, "message_id": None}
                    self._queue("FULL", bin_name, percent, self._full_text(bin_name, percent), True)
                elif now - st["last_sent"] >= self.remind_seconds and now >= st["ack_until"]:
                    st["last_sent"] = now
                    st["reminders"] += 1
                    minutes = int((now - st["full_since"]) // 60)
                    self._queue("REMINDER", bin_name, percent,
                                self._reminder_text(bin_name, percent, minutes), True)
            elif st is not None and percent <= EMPTIED_PERCENT:
                del self.state[bin_name]
                who = f" by {st['claimed_by']}" if st["claimed_by"] else ""
                self._queue("EMPTIED", bin_name, percent,
                            f"✅ EchoBin: the {bin_name.upper()} bin was emptied{who} "
                            f"(now {percent}%). Thank you!", False, st["claimed_by"] or "")

    # ------------------------------------------------------ message text
    def _where(self):
        return f"\nLocation: {self.location}" if self.location else ""

    def _full_text(self, bin_name, percent):
        if bin_name == "reject":
            return (f"🔴 EchoBin: the REJECT bin is {percent}% full.\n"
                    "Please empty it and check the items by hand: the sorter was not sure "
                    f"what they were.{self._where()}")
        return (f"🔴 EchoBin: the {bin_name.upper()} bin is {percent}% full.\n"
                f"Please empty it.{self._where()}")

    def _reminder_text(self, bin_name, percent, minutes):
        since = f" after {minutes} min" if minutes >= 1 else ""
        return (f"⏰ Reminder: the {bin_name.upper()} bin is still full ({percent}%)"
                f"{since}. Please empty it.{self._where()}")

    def status_text(self):
        now = self.clock()
        lines = ["EchoBin bins right now:"]
        with self._lock:
            for name in BIN_ORDER:
                reading = self.levels.get(name)
                if reading is None or now - reading[1] > STALE_SECONDS:
                    lines.append(f"⚪ {name.title()}: no data")
                    continue
                p = reading[0]
                mark = "🔴" if p >= FULL_PERCENT else ("🟡" if p >= 60 else "🟢")
                lines.append(f"{mark} {name.title()}: {p}%")
        return "\n".join(lines)

    # ------------------------------------------------------------ sending
    def _queue(self, kind, bin_name, percent, text, button=False, by=""):
        self._outbox.put((kind, bin_name, percent, text, button, by))

    def flush(self):
        """Send everything waiting, in this thread. Used by the tests."""
        while True:
            try:
                item = self._outbox.get_nowait()
            except queue.Empty:
                return
            self._deliver(*item)

    def _sender_loop(self):
        while True:
            self._deliver(*self._outbox.get())

    def _deliver(self, kind, bin_name, percent, text, button=False, by=""):
        buttons = None
        if button:
            buttons = {"inline_keyboard": [[{"text": "✅ I'm on it",
                                             "callback_data": f"ack:{bin_name}"}]]}
        reply = self._send(text, buttons=buttons)
        ok = bool(reply and reply.get("ok"))
        if button and ok:
            with self._lock:
                st = self.state.get(bin_name)
                old = st["message_id"] if st else None
                if st:
                    st["message_id"] = (reply.get("result") or {}).get("message_id")
            if old and kind == "REMINDER":          # one live button per bin
                self._remove_button(old)
        self._log(kind, bin_name, percent, ok, by)

    def _log(self, kind, bin_name, percent, ok, by=""):
        try:
            self._upgrade_log()
            new = not os.path.exists(self.log_file)
            with open(self.log_file, "a", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(LOG_HEADER)
                w.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.clock())),
                            kind, bin_name, percent, int(ok), by])
        except OSError:
            pass

    def _upgrade_log(self):
        """The first version of the log had no "by" column. Add it so old files still load."""
        if not os.path.exists(self.log_file):
            return
        with open(self.log_file, newline="", encoding="utf-8") as f:
            rows = list(csv.reader(f))
        if rows and rows[0] == LOG_HEADER[:5]:
            rows = [LOG_HEADER] + [r + [""] for r in rows[1:]]
            with open(self.log_file, "w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerows(rows)

    def _api(self, method, params, timeout=15):
        """Call the Telegram Bot API. Returns the decoded JSON or None. The URL holds the
        token, so it is never printed."""
        url = f"{self.api_base}/bot{self.token}/{method}"
        data = urllib.parse.urlencode(params).encode("utf-8")
        try:
            with urllib.request.urlopen(url, data=data, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception:
            return None

    def _send(self, text, chat_id=None, buttons=None):
        params = {"chat_id": chat_id or self.chat_id, "text": text}
        if buttons:
            params["reply_markup"] = json.dumps(buttons)
        reply = self._api("sendMessage", params)
        if not (reply and reply.get("ok")):
            print("Could not send the Telegram message. Check the internet, the bot token "
                  "and that the bot is in the group.")
        return reply

    def send_text(self, text, chat_id=None):
        reply = self._send(text, chat_id)
        return bool(reply and reply.get("ok"))

    def _remove_button(self, message_id, chat_id=None):
        self._api("editMessageReplyMarkup",
                  {"chat_id": chat_id or self.chat_id, "message_id": message_id,
                   "reply_markup": json.dumps({"inline_keyboard": []})})

    # ---------------------------------------------------------- listening
    def handle_callback(self, cb):
        """A worker pressed "I'm on it"."""
        msg = cb.get("message") or {}
        chat = (msg.get("chat") or {}).get("id")
        data = cb.get("data") or ""
        answer = lambda text: self._api("answerCallbackQuery", {
            "callback_query_id": cb.get("id"), "text": text})
        if str(chat) != self.chat_id or not data.startswith("ack:"):
            return
        bin_name = data[4:]
        user = cb.get("from") or {}
        name = user.get("first_name") or user.get("username") or "A worker"
        with self._lock:
            st = self.state.get(bin_name)
            if st is None:
                reply, claim = "That bin is already emptied. Thank you!", False
            elif st["claimed_by"]:
                reply, claim = f"{st['claimed_by']} is already on it.", False
            else:
                st["claimed_by"] = name
                st["ack_until"] = self.clock() + self.ack_seconds
                st["last_sent"] = self.clock()
                reply, claim = "Thanks! Reminders for this bin are paused.", True
            percent = self.levels.get(bin_name, (0, 0))[0]
        answer(reply)
        if claim:
            if msg.get("message_id"):
                self._remove_button(msg["message_id"], chat)
            self.send_text(f"👷 {name} is emptying the {bin_name.upper()} bin.", chat_id=chat)
            self._log("ACK", bin_name, percent, True, name)

    def handle_update(self, upd):
        if upd.get("callback_query"):
            self.handle_callback(upd["callback_query"])
            return
        msg = upd.get("message") or {}
        text = (msg.get("text") or "").strip()
        chat = (msg.get("chat") or {}).get("id")
        if not text.startswith("/") or chat is None:
            return
        command = text.split()[0].split("@")[0].lower()
        if command == "/id":                       # helps with setup, reveals nothing secret
            self.send_text(f"This chat's id is {chat}", chat_id=chat)
            return
        if str(chat) != self.chat_id:              # everything else: workers' group only
            return
        if command == "/status":
            self.send_text(self.status_text(), chat_id=chat)
        elif command in ("/start", "/help"):
            self.send_text("EchoBin bot. I post here when a bin is full or emptied.\n"
                           "/status shows how full every bin is.", chat_id=chat)

    def poll_once(self, wait=25):
        params = {"timeout": wait}
        if self._offset is not None:
            params["offset"] = self._offset
        reply = self._api("getUpdates", params, timeout=wait + 10)
        if not reply or not reply.get("ok"):
            return False
        for upd in reply.get("result", []):
            self._offset = upd["update_id"] + 1
            self.handle_update(upd)
        return True

    def _listen_loop(self):
        while True:
            if not self.poll_once():
                time.sleep(5)


# --------------------------------------------------------------- helper CLI
def _cli(argv):
    n = WorkerNotifier.from_env()
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "find-chat":
        if not n.token:
            print("Set ECHOBIN_TELEGRAM_BOT_TOKEN first.")
            return 1
        reply = n._api("getUpdates", {"timeout": 0})
        if not reply or not reply.get("ok"):
            print("Telegram refused or could not be reached. Most often the token is mistyped: "
                  "copy it again from BotFather and set it with no quotes or spaces.")
            return 1
        seen = {}
        for upd in reply.get("result", []):
            chat = (upd.get("message") or upd.get("my_chat_member") or {}).get("chat")
            if chat:
                seen[chat["id"]] = chat.get("title") or chat.get("first_name") or "private chat"
        if not seen:
            print("No chats yet. Add the bot to the group, send a message in the group "
                  "(for example /id), then run this again.")
            return 1
        for cid, name in seen.items():
            print(f"{cid}    {name}")
        print("Use the number of the workers' group as ECHOBIN_TELEGRAM_CHAT_ID.")
        return 0
    if cmd == "test":
        if not n.enabled:
            print("Set ECHOBIN_TELEGRAM_BOT_TOKEN and ECHOBIN_TELEGRAM_CHAT_ID first.")
            return 1
        ok = n.send_text("✅ EchoBin test message. Worker alerts are working.")
        print("Sent." if ok else "Failed.")
        return 0 if ok else 1
    print("Usage: python echobin_telegram.py find-chat | test")
    return 1


if __name__ == "__main__":
    sys.exit(_cli(sys.argv))
