# Miku

Miku stays running and takes the moderator actions you configure: remove, approve, lock, distinguish a reply, flair, sticky, ban, and answer modmail. Actions are performed by the Reddit account Miku logs in as, and they show up in the mod log as that account.

The bot uses Reddit's official API. It watches the communities where that account is a moderator.

Reddit no longer creates new script apps for bots like this one. [`devvit/`](devvit/README.md) has the same rules rebuilt as a Devvit app (`miku01-bot`) that runs on Reddit's servers.

## What you need

- A Reddit account that moderates the community. Use a separate bot account when you can, and invite it with the **access**, **posts**, **flair**, and **mail** permissions.
- An approved Reddit **script** app on that account. Create one at <https://www.reddit.com/prefs/apps> (type **script**, redirect uri `http://localhost:8080`). Put the client id and secret in `.env`.
- Reddit stopped accepting **new** public Data API requests on 31 October 2026. This bot runs with an app that already has access. Register that existing app at <https://developers.reddit.com/app-registration> before 12 January 2027, or it starts losing access. Remaining public API access ends in March 2027. The migration bounty closes on 30 November 2026.

## Set up

On the machine that will run the bot:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
cp .env.example .env
cp config.example.yaml config.yaml
```

On Windows PowerShell:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
copy .env.example .env
copy config.example.yaml config.yaml
```

Edit `.env` with the script app's id, secret, username, and password. Use an account without two-factor authentication. PRAW logs in again with the password about every hour, and a one-time code is only valid once, so `your-password:123456` keeps a 2FA account running for roughly an hour at most. It is only useful for a short test.

Edit `config.yaml`:

1. In `bot.user_agent`, replace `REPLACE_USERNAME` with the Reddit account Miku logs in as. The example already identifies the app as `miku`.
2. Replace `REPLACE_ME` with the community name, without `r/`.
3. Leave `dry_run: true` until a check looks right.
4. Enable one rule at a time by setting `enabled: true`.

Then:

```bash
miku check
miku rules
miku run
```

`check` confirms the login and prints Miku's moderator permissions. `run` keeps going until you stop it. While `dry_run` is true, matching rules are written to the log and to `data/state.sqlite`, and Reddit is left unchanged.

Watch what it would have done:

```bash
miku status
```

When the log matches what a moderator should do, set `dry_run: false` in `config.yaml`, or start one live session with:

```bash
miku run --live
```

Dry-run rows do not block a later live run. Items still in the queue are acted on for real after you leave dry-run.

## Rules

Rules run from top to bottom. The first match wins. Set `stop_after_match: false` on a rule when a later rule should also run.

Every key under `when` must match. Put `(?i)` at the start of a regex when the match should ignore case.

| Condition | Matches when |
| --- | --- |
| `title_regex`, `body_regex`, `title_or_body_regex` | The text matches that regex |
| `any_regex` | Any pattern matches the title or body |
| `domain_in`, `domain_regex` | The post's domain is in the list, or matches |
| `link_flair_in` | The post flair is one of the values |
| `author_is` | The author is one of the usernames |
| `author_deleted` | The author is missing |
| `account_age_less_than_days`, `account_age_greater_than_days` | Account age |
| `combined_karma_less_than`, `combined_karma_greater_than`, `comment_karma_less_than`, `link_karma_less_than` | Karma |
| `report_count_at_least` | Report count |
| `is_self`, `over_18`, `removed`, `approved`, `locked` | That flag equals the value. `removed` means removed by a moderator, a filter, or Reddit. A post the author deleted is not `removed`; use `author_deleted` |
| `modmail_subject_regex`, `modmail_body_regex` | Modmail subject or latest body |
| `modmail_from_participant` | The latest message is from the user, which is required for replies |
| `modmail_is_internal` | The conversation is a private mod thread |
| `match_all: true` | No `when` block; the rule matches every item of its type |

`on` can include `submission`, `comment`, `modqueue`, `reports`, `edited`, and `modmail`. A rule on `submission` or `comment` also checks those items when they show up in the mod queue, reports, or the edited list. Use `on: [edited]` (or `modqueue`, `reports`) for a rule that should only run on items from that list.

Flags such as `enabled`, `dry_run`, `spam`, `distinguish`, and `sticky` must be `true` or `false` without quotes. A quoted `"false"` is rejected, because it is text, not a flag.

Reply text can include `{author}`, `{subreddit}`, `{permalink}`, `{title}`, `{url}`, `{domain}`, and `{body}`. The same placeholders work in `flair.text`, `report.reason`, the ban `message` and `note`, and `modmail_reply.body`. Any other `{...}` is rejected when the config loads. Write `{{` and `}}` for a literal brace. `{title}`, `{url}`, and `{body}` repeat the user's own text inside a moderator reply, so leave them out of removal messages for spam.

### Actions

| Action | What it does |
| --- | --- |
| `approve` | Approve the post or comment |
| `remove` | Remove it. `mod_note` is the private note (100 characters max). `reason_id` is a subreddit removal reason. `spam: true` removes it as spam |
| `lock`, `unlock` | Lock or unlock |
| `reply` | Public reply. `distinguish: true` marks it as a moderator. `sticky: true` stickies that reply. `lock: true` locks the reply |
| `ignore_reports` | Ignore reports on the item |
| `flair` | Set post flair with `text` or `template_id` |
| `nsfw`, `sfw`, `spoiler`, `unspoiler` | Set those post flags |
| `sticky` | Sticky or unsticky a post (`state`, `bottom`) |
| `contest_mode` | Turn contest mode on or off (`state`) |
| `suggested_sort` | Set the suggested sort |
| `report` | Send the item back to the queue with `reason` |
| `ban`, `unban` | Ban or unban the author. Both require `confirm: true`. A ban also requires `permanent: true` or `permanent: false` with `duration_days` |
| `modmail_reply` | Reply in the conversation. Requires `modmail_from_participant: true` |
| `modmail_archive`, `modmail_highlight`, `modmail_unhighlight` | Archive or highlight the conversation |
| `mute`, `unmute` | Mute the modmail participant for 3, 7, or 28 days |

Miku does not vote.

## Run it on a VM

A Linux VM with systemd keeps the process up across crashes and reboots. Config errors exit with code 2 and are not restarted. Anything else restarts after 15 seconds.

```bash
sudo useradd --system --create-home --home-dir /opt/miku miku
sudo mkdir -p /opt/miku
sudo rsync -a --exclude .git --exclude .venv --exclude data --exclude .env --exclude config.yaml ./ /opt/miku/
sudo python3 -m venv /opt/miku/.venv
sudo /opt/miku/.venv/bin/pip install -e /opt/miku
sudo cp /opt/miku/.env.example /opt/miku/.env
sudo cp /opt/miku/config.example.yaml /opt/miku/config.yaml
sudo $EDITOR /opt/miku/.env
sudo $EDITOR /opt/miku/config.yaml
sudo mkdir -p /opt/miku/data
sudo chown -R miku:miku /opt/miku
sudo chmod 600 /opt/miku/.env
sudo cp /opt/miku/deploy/miku.service /etc/systemd/system/miku.service
sudo systemctl daemon-reload
sudo systemctl enable --now miku
sudo journalctl -u miku -f
```

The unit makes the system read-only for Miku except `/opt/miku/data`, where the state database, log, lock file, and heartbeat live. If you move `state.path` or `log.path` outside `data/`, add that directory to `ReadWritePaths` in the unit.

Only one Miku process can use a state database at a time. A second `miku run` exits with code 2 and says another process is running.

Check the last loop time in `/opt/miku/data/heartbeat`. `miku status` prints the action log. After you edit `config.yaml`, restart with `sudo systemctl restart miku`.

Leave `dry_run: true` for the first service start. Read the journal, then set `dry_run: false` and restart when the actions are the ones you want.

## Limits that protect the community

- `dry_run` defaults to true.
- Live mode stops at `max_actions_per_hour` (default 120) and resumes as those actions age out.
- A ban is ignored unless the rule sets `confirm: true` and says whether it is permanent.
- Modmail replies only run when the latest message is from the participant, so Miku does not answer itself.
- Modmail older than `modmail_max_age_hours` (default 48) is ignored.
- A successful action is not repeated. A rejected action is retried after 15 minutes, and immediately if that action's settings change. A server error is retried on the next pass. Before a reply is retried after a timeout or server error, Miku checks its own recent comments and does not post it again if the first attempt went through.
- A ban or unban on a deleted account is skipped, not retried.
- Failed rows older than 30 days are pruned at startup. Successful rows are kept, because they stop an action from repeating.

## Tests

```bash
pip install pytest
pytest
```
