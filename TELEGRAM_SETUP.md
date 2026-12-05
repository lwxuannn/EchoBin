# EchoBin Telegram bot: setup for teammates

The bot sends a message to a Telegram group when a bin is full, reminds the workers until it is emptied, and says thank you when it is. Anyone in the group can type `/status` to see how full every bin is.

You do **not** need the hardware to try it.

## What you need

- Python 3.12 (the same one used for the rest of the project)
- A Telegram account
- These files from the repo, all in the **same folder**: `echobin_telegram.py`, `telegram_demo.py`, `echobin_host.py`
- Nothing to install: the bot uses only Python's built-in libraries

## Rules (please read)

- **Never** put the bot token in the code, in GitHub, or in a group chat. Anyone with the token controls the bot.
- If the token leaks, send `/revoke` to @BotFather. It gives a new token and stops the old one.
- Only **one laptop at a time** should run the bot with the same token, otherwise `/status` replies late or not at all. The easiest fix is to make **your own bot** (step 1) and add it to the shared group.

## Step 1: make your own bot

1. In Telegram, search for **@BotFather** and open the chat.
2. Send `/newbot`.
3. It asks for a name. Type `EchoBin Alerts`.
4. It asks for a username. It must be unique and end in `bot`, for example `EchoBinAlertsBot`. If it is taken, add something, like `EchoBin_YourName_bot`.
5. BotFather replies with a **token** like `123456789:AAH...`. Copy it. Keep it private.

## Step 2: add the bot to the group

1. Open the shared EchoBin group in Telegram (or make a new group with your teammates).
2. Open the group's settings, choose **Add member**, search for your bot's username and add it.
3. Send any message in the group, for example `hello`.

## Step 3: open a terminal in the EchoBin folder

1. Open the EchoBin folder in File Explorer.
2. Click the address bar at the top, type `cmd` and press Enter.
3. A black window opens, already in that folder. Use this window for every command below.

## Step 4: set the token and find the group

Type each line and press Enter. Use your own token. No quotes, no spaces around `=`.

```
set ECHOBIN_TELEGRAM_BOT_TOKEN=123456789:AAH-your-real-token
python echobin_telegram.py find-chat
```

It prints a line like:

```
-1001234567890    EchoBin team
```

That number is the group's **chat ID**. Set it, then send a test message:

```
set ECHOBIN_TELEGRAM_CHAT_ID=-1001234567890
python echobin_telegram.py test
```

A message "EchoBin test message. Worker alerts are working." should appear in the group.

## Step 5: try the full demo (about 2 minutes)

```
python telegram_demo.py
```

It pretends the glass bin fills up. The group receives:

1. 🔴 a full alert when the bin passes 80%
2. ⏰ a reminder every 30 seconds while nobody empties it
3. ✅ an "emptied" message

While it runs:

- Press **✅ I'm on it** under a full alert or reminder. The group sees "👷 your name is emptying the GLASS bin", the button disappears and reminders for that bin pause for 60 minutes. The final message then says who emptied it.
- Type `/status` in the group. The bot replies with the bin levels.

## Later: with the real hardware

```
python echobin_host.py live
```

The same alerts now come from the real sensors. Optional settings, set before running:

```
set ECHOBIN_LOCATION=Block A, ground floor bin room
set ECHOBIN_REMIND_MINUTES=30
```

The bot also writes every message it sends to `telegram_alerts.csv` (time, kind, bin, percent, delivered, by).

## Alerts page on the dashboard

Put `dashboard/alert_stats.py` and `dashboard/pages/Alerts.py` in the repo (same folders). Start the dashboard as usual, sign in on the main page, then open **Alerts** in the sidebar. It shows how many alerts were sent, which bins are still waiting, who responded, and the average minutes from "full" to "emptied". Run the dashboard from the same folder where `telegram_alerts.csv` is written (or set `ECHOBIN_DATA_DIR`).

## Something went wrong?

| What you see | What to do |
|---|---|
| `can't open file ... echobin_telegram.py` | The file is not in this folder. Copy it into the folder the terminal is in. |
| `Telegram refused or could not be reached` | The token is mistyped or Telegram is blocked. Copy the token again from BotFather. Test it in a browser: `https://api.telegram.org/bot<token>/getMe` should show `"ok":true`. Try your phone's hotspot. |
| `No chats yet` | Add the bot to the group, send a message in the group, run `find-chat` again. |
| No message arrives after `test` | The chat ID is wrong, or the bot is not in the group. Run `find-chat` again. |
| `/status` does not answer | The bot only answers while `telegram_demo.py` or `echobin_host.py live` is running, and only in the group set as the chat ID. |
| Settings gone after reopening the terminal | The `set` lines only last until the window closes. Run them again in the new window. |
