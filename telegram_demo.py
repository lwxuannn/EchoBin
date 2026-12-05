"""
Demo of the EchoBin worker alerts, no hardware needed.

It pretends the glass bin fills up, stays full, then gets emptied, and sends the REAL
Telegram messages to your group. The other bins sit at fixed levels so /status has
something to show.

    set ECHOBIN_TELEGRAM_BOT_TOKEN=<token>
    set ECHOBIN_TELEGRAM_CHAT_ID=<group id>
    python telegram_demo.py

Timeline (about 2 minutes, press Ctrl+C to stop early):
    0 - 25 s    glass fills from 40% to 90%        -> FULL message when it passes 80%
    25 - 85 s   nobody empties it                  -> REMINDER every 30 s
    85 s        "a worker empties the bin"         -> EMPTIED message
    any time    press "I'm on it" under a message: the group sees your name and the reminders pause
    then        stays up for 5 more minutes so you can type /status in the group

Options:  --remind-seconds 30   how often the reminder repeats (the real default is 30 min)
          --listen-minutes 5    how long to keep answering /status at the end
"""
import argparse
import time

from echobin_telegram import WorkerNotifier

OTHER_BINS = {"metal": 20, "plastic": 55, "paper": 40, "reject": 10}


def run(notifier, remind_seconds=30, listen_minutes=5, sleep=time.sleep, say=print):
    """Play the story. `sleep` and `say` can be replaced, which is how it is tested."""
    notifier.remind_seconds = remind_seconds

    def tick(glass):
        notifier.update("glass", glass)
        for name, percent in OTHER_BINS.items():
            notifier.update(name, percent)
        sleep(1)

    say("Glass bin filling up...")
    for glass in range(40, 91, 2):                       # 26 s
        tick(glass)
        if glass in (40, 80, 90):
            say(f"  glass {glass}%")
    say("Nobody empties it. Waiting for reminders...")
    for _ in range(60):                                  # 60 s at 90%
        tick(90)
    say("A worker empties the glass bin.")
    for glass in (60, 20, 8):
        tick(glass)
    say(f"Done. Type /status in the group; this keeps answering for {listen_minutes} min "
        "(Ctrl+C to stop).")
    for _ in range(int(listen_minutes * 60)):
        tick(8)


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--remind-seconds", type=float, default=30)
    p.add_argument("--listen-minutes", type=float, default=5)
    args = p.parse_args()
    notifier = WorkerNotifier.from_env()
    if not notifier.enabled:
        print("Set ECHOBIN_TELEGRAM_BOT_TOKEN and ECHOBIN_TELEGRAM_CHAT_ID first "
              "(see the top of echobin_telegram.py).")
        return 1
    notifier.start()
    try:
        run(notifier, args.remind_seconds, args.listen_minutes)
    except KeyboardInterrupt:
        print("Stopped.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
