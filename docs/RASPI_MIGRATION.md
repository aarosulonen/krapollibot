# Raspberry Pi migration from CSV to SQLite

Run this procedure on the Pi during an agreed maintenance window. Use the
latest state of the stopped service. Keep credentials, data and logs private.

## 1. Prepare and rehearse

- Identify the service manager, service account, current release, virtual
  environment, working directory and actual CSV directory. For systemd, inspect
  `systemctl show "$UNIT" -p MainPID -p User -p WorkingDirectory -p FragmentPath -p Restart`
  and `/proc/<pid>/cwd`. Record the original unit, overrides, launch command,
  permissions and timers for rollback. Keep the token out of command output.
- Install the new release and dependencies separately. Include the entire
  `krapollibot/` package, `tests/` and root launchers. Preserve the old release
  and environment. Install with `"$PY" -m pip install --require-hashes -r requirements.lock`.
  Set `LoadCredential=bot_token:/etc/krapollibot/bot_token` in the systemd
  service or set `KRAPOLLI_TOKEN_FILE` to the absolute path of a private
  token file. Tests and offline tools run without credentials.
  Verify the service owns the private database
  file (0600) and its directory (0700).
- Run Bash as the service account. Set the variables below before running the
  commands. Use absolute paths and private directories with mode `0700` on a
  local filesystem that supports hard links. Allow disk space for the archive,
  temporary tables and backups, and memory for the comparison database.

| Variable | Value |
| --- | --- |
| `UNIT` | Confirmed systemd service name, if applicable |
| `NEW` | New release directory |
| `PY` | Python executable in the new virtual environment |
| `SRC` | Current CSV directory |
| `DATA` | New, empty database directory |
| `SAFE` | Separate, new recovery directory |

Stop at the first error. Rehearse the full import and recovery in isolated
directories with synthetic data. The tests cover blocked imports, deliberate
corruption, interrupted publication, queued votes and SQLite restoration.

```bash
cd "${NEW:?}"
"${PY:?}" -c 'import sys, sqlite3, zoneinfo; assert sys.version_info >= (3,11); assert sqlite3.sqlite_version_info >= (3,25); zoneinfo.ZoneInfo("Europe/Helsinki")'
"$PY" -m unittest discover
```

**Schedule the cutover** after the old bot closes polls in the morning and
before anyone opens a new one. Check Telegram for open polls and confirm that
the bot has processed the final votes. An empty local registry alone is
insufficient. Postpone the migration if any poll is still open. Votes without
user IDs cannot reliably be matched to later changes or retractions. Never
clear the registry by hand. Startup and morning maintenance do not create polls.

## 2. Stop the service and protect the source

1. Disable timers, secondary supervisors and any other automatic launchers.
   For systemd, run `sudo systemctl stop "$UNIT"`. In a temporary unit override,
   put `[Service]` on one line and `Restart=no` on the next. Run
   `sudo systemctl daemon-reload` and check
   `systemctl show "$UNIT" -p Restart -p MainPID`. Keep restarts disabled
   throughout cutover and rollback.
2. Confirm that no process writes to the files or uses the same Telegram
   token. Make a fresh, protected recovery copy of the current CSV files.
   Check readability and compare each file’s checksum with its source.
   Keep the originals intact and use files from a single snapshot.
3. Inventory `answers_data.csv`, `registered_groups.csv`, `last_polls.csv` and
   `poll_id_to_chat_id.csv`. Investigate missing files. Vote history alone
   cannot establish which polls are open. The importer archives the legacy
   group list when present.

## 3. Import and verify offline

Start with an empty options array. Use the same options for every verification.
Choose a new destination. Never use `--empty` for an upgrade.

```bash
OPTIONS=()
(
  set -eu
  umask 077
  cd "${NEW:?}"
  export KRAPOLLI_DATA_DIR="${DATA:?}"
  DB="$DATA/krapolli.sqlite3"
  test -s "${SRC:?}/answers_data.csv"
  test ! -e "$DB"
  "${PY:?}" migrate.py --source "$SRC" --output "$DB" "${OPTIONS[@]}"
  "$PY" migrate.py --source "$SRC" --output "$DB" --verify "${OPTIONS[@]}"
  "$PY" recovery.py check
  "$PY" recovery.py backup --output "${SAFE:?}/before-start.sqlite3"
  "$PY" migrate.py --source "$SRC" --output "$SAFE/before-start.sqlite3" --verify "${OPTIONS[@]}"
)
```

### Interpret the results

- **Exit code 1** indicates an error. **Exit code 2** leaves a database for
  inspection and blocks startup. Keep the service configuration unchanged.
  Inspect `blockers`, `issues` and the affected source rows locally. Retry in a
  new destination directory. Never bypass the startup check with SQL.
- Review each exception before allowing it. A missing `last_polls.csv` or
  `poll_id_to_chat_id.csv` requires a separate check and a file-specific option
  such as `OPTIONS+=(--allow-missing last_polls.csv)`. Add approved options
  immediately after `OPTIONS=()`.
- `OPTIONS+=(--allow-archived invalid_score)` and
  `OPTIONS+=(--allow-archived missing_link)` each approve an entire category.
  Review every affected row first. The archive retains these rows and group
  statistics exclude them.
- Open polls, conflicting duplicate votes, invalid column counts and imports
  with no usable votes block activation. Resolve discrepancies with the data
  owner. Preserve the original records and document any corrections.

**Proceed only if** every command succeeds, `ready` is true, `blockers` is
empty, the archive count matches the sum of source records and the independent
audit passes. Compare group and user counts and several known statistics.
Confirm that `recovery.py check` reports zero active polls, pending publications
and queued events. Leave unknown identities and missing dates unresolved.

## 4. Start once and monitor

Configure the service to run the new environment’s Python executable and the
new release’s `Sanuli_bot.py`. Set the working directory and
`KRAPOLLI_DATA_DIR` in the service configuration. Confirm the latter points
to the verified `DATA` directory. Keep `Restart=no`. For systemd, run
`sudo systemctl daemon-reload`, check the settings and run
`sudo systemctl start "$UNIT"` once. Even a failed startup can change Telegram state.

Check logs, process count, open polls and historical statistics. In an agreed
test group, use `/krapolli`, change a vote, retract it and try the admin
command `/force_poll`. Confirm that the old poll closes before its replacement
appears. Verify that only SQLite changes and that the poll closes at 08:00
Europe/Helsinki. Restore the normal restart policy after acceptance. Keep the
old bot and its timers disabled.

## 5. Recover an uncertain publication or missing poll route

Stop the bot, disable restarts and take a fresh protected SQLite backup.
From `NEW`, export `KRAPOLLI_DATA_DIR="$DATA"`. Run `"$PY" recovery.py list`
locally to see pending chats and queued poll IDs. Their order does not establish
a relationship. Verify the chat, bot message and poll ID against a trusted
Telegram event. Set `CHAT`, `MSG` and `POLL` to the verified identifiers as needed.

Choose only the action supported by the evidence.

- **Published and still open.** Run `"$PY" recovery.py attach --chat "$CHAT" --message "$MSG" --poll "$POLL" --confirmed`.
- **Confirmed never sent.** Run `"$PY" recovery.py not-sent --chat "$CHAT" --confirmed` to allow a new request in that chat.
- **Queued events for a separate, closed poll.** Run `"$PY" recovery.py closed --chat "$CHAT" --poll "$POLL" --confirmed`. This leaves any separate pending publication in place.

Attaching a poll replays queued changes and retractions in arrival order.
If evidence is incomplete, retain the pending publication and queue. Check
the result with `"$PY" recovery.py check` before proceeding.

## 6. Roll back

**Before any startup attempt**, restore the old code, service configuration,
working directory, virtual environment and original CSV paths. Reload the
configuration, start the old service once and confirm only one instance runs.

**After any startup attempt, including a failed one**, stop the new service
and keep restarts disabled. Preserve the database and SQLite sidecar files
together. Also take a consistent snapshot with
`KRAPOLLI_DATA_DIR="$DATA" "$PY" recovery.py backup --output "$SAFE/after-start.sqlite3"`.
Use a fresh filename each time. Check Telegram for publications or closures
that may have occurred before the database recorded them. Preserve pending updates.

- If `migrate.py --verify` succeeds against the stopped database with the same
  sources and options **and** Telegram state is demonstrably unchanged, follow
  the pre-start rollback procedure.
- If state changed or remains uncertain, keep the latest intact SQLite state
  and repair the SQLite deployment. Rehearse recovery by copying the newest
  consistent backup to `krapolli.sqlite3` in a new private directory named by
  `RESTORE`. Run `KRAPOLLI_DATA_DIR="$RESTORE" "$PY" recovery.py check` and
  resolve queued events before restarting. Preserve the original database.
  Older snapshots require reconciliation of later events. There is no
  automatic lossless conversion back to CSV.
- Before restarting, confirm the service unit, data path and supervisors.
  Reload systemd with `sudo systemctl daemon-reload` after unit changes. Restore
  the normal restart policy once operation is verified. Protect backups and
  test restoration regularly.
