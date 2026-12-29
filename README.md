# Krapollibot

Krapollibot is a Telegram bot designed to manage and analyze polls in group chats. It allows users to create polls, track answers, and analyze poll data for multiple groups.

## Features

- Create and manage polls in Telegram groups
- Track poll answers with timestamps
- Handle poll data for multiple groups
- Automatic poll closing functionality
- Analyze poll data

## Project layout

- `krapollibot/app.py` registers commands and runs the maintenance task.
- `krapollibot/handlers.py` handles Telegram messages and poll answers.
- `krapollibot/lifecycle.py`, `storage.py` and `analysis.py` manage polls, SQLite and statistics.
- `krapollibot/tools/` contains the offline importer, independent audit and recovery tools.
- `krapollibot/assets/` contains the image and audio used by commands.
- `tests/` contains isolated regression tests.

Run commands from the repository root. `python3 -m krapollibot` and the existing
`python3 Sanuli_bot.py` start the same application. The root scripts
`migrate.py` and `recovery.py` keep existing maintenance commands compatible.

## Setup

### Prerequisites

- Python 3.11+ with Europe/Helsinki timezone data
- A Telegram bot token from [BotFather](https://core.telegram.org/bots#botfather)

### Installation

1. From the repository root, install the dependencies in a virtual environment.

    ```bash
    python3 -m venv .venv
    . .venv/bin/activate
    python3 -m pip install --require-hashes -r requirements.lock
    ```

2. Store the BotFather token on one line in a private file outside the checkout
   (mode `0600`). Set `KRAPOLLI_TOKEN_FILE` to its absolute path or provide the
   systemd credential `bot_token`. Tests and offline tools need no token.

### Running the Bot

For a **new, empty installation only**, create the SQLite database once.
Set `KRAPOLLI_DATA_DIR` to an existing private absolute directory. It defaults
to the repository root. Use a private directory outside the checkout for deployments. The bot expects an initialized `krapolli.sqlite3` with owner-only permissions (0600).

```bash
python3 migrate.py --empty --output "${KRAPOLLI_DATA_DIR:-$PWD}/krapolli.sqlite3"
python3 Sanuli_bot.py
```

## Usage

Add the bot to your Telegram group and send `/krapolli` to start a poll.
The poll day starts at 08:00 Helsinki time. The bot automatically closes
expired polls and retries failed closures. Someone in the group must send
a command to start the next poll.

Polls are public within the group. When someone votes 5, the bot replies
`@username selitä`. If the voter has no username, it uses their full name.

| Command | What it does |
| --- | --- |
| `/krapolli` | Post the daily poll unless one is already active for today. |
| `/force_poll` | Close the current poll and post a new one (group admins only). If closing fails, the bot keeps tracking the old poll and sends no replacement. |
| `/meitsi` | Show the average and count of your nonzero votes in this chat. |
| `/putki` | Show your longest streak of consecutive days with a nonzero vote in this chat. |
| `/eka_krapula` | Show the average time of day of the first nonzero vote in each poll. |
| `/milloinviimeks5` | Show the latest dated vote of 5 and the voter's username, or `tuntematon` if unavailable. |
| `/start` | Show instructions. |
| `/current_time` | Show the current Helsinki time. |
| `/help` | Send a cat photo. |
| `/moro` | Send a sound clip. |

## Data Storage

Run one bot process per database. SQLite stores groups, polls and
votes. The active message and Telegram poll ID of each new poll are committed
together. Closed poll IDs remain available for delayed votes. Each identified
user has at most one current vote per poll. A retraction removes that vote.

The bot stores Telegram user IDs for personal statistics. By default, it
leaves the username field empty on new votes. Set `KRAPOLLI_NAMED_VOTES=1`
to save usernames with votes. This setting does not affect the immediate
reply to a 5. When a vote has no saved username, `/milloinviimeks5` uses
the stored user ID to look up the current username on Telegram if possible.

The offline importer reads `answers_data.csv`, `registered_groups.csv`,
`last_polls.csv` and `poll_id_to_chat_id.csv`. The original files stay untouched.
The database includes an archive of original CSV rows, including rows omitted
from statistics. Treat this archive and all database backups as sensitive.
The archive is a snapshot and does not change when a live vote is retracted.

User ID zero and missing IDs represent unknown users. Their votes can count
in group statistics but never identify an account. Missing times stay unknown.
Undated votes with a known user count for personal totals and averages only.
File modification times are never used.
An uncertain send blocks further sends to that chat until reviewed. Votes
and retractions without a known route are queued for verified recovery.

## Tests

Run `python3 -m unittest discover` with the dependencies installed. Tests use
mock Telegram calls and isolated data.


## Acknowledgements

- [python-telegram-bot](https://github.com/python-telegram-bot/python-telegram-bot)
