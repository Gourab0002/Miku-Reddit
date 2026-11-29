# Miku as a Devvit app (miku01-bot)

This folder is Miku rebuilt as a [Reddit Developer Platform](https://developers.reddit.com/docs/) (Devvit) app. Reddit no longer creates new script apps for the PRAW bot ("Max clients have been reached"), so this version runs on Reddit's own servers instead of a VPS. The Python bot in `src/` is unchanged.

It uses Devvit Web (`devvit.json` and a Node server), the format the current docs and templates use. The older Blocks format is deprecated in Devvit 0.15.

## How it works

- **No polling.** Reddit calls the app when something happens: a new post or comment, an edit, a report, AutoModerator filtering something, or a modmail message.
- **The app is its own account.** A Devvit app acts as its own app account, **u/miku01-bot**, not as the person who owns it and not as u/Drago4k_MikuBot. Gourab's own Reddit account owns the app on developers.reddit.com, and a moderator of the community installs it. Replies, removals, flair and modmail replies all show up as u/miku01-bot. There's no password, client id or 2FA to manage.
- **State lives in Redis.** Devvit's per-installation Redis replaces `state.sqlite`.
- **Retries use the scheduler.** A failed action is retried as a one-off scheduled job, at most 5 attempts in total, like `MAX_RETRY_ATTEMPTS` in the Python bot.

## Rules

The rules use the same format as `config.example.yaml`, written as JSON in the **Rules (JSON)** setting. Matching follows the Python engine:

- every condition in `when` must hold (AND);
- the first rule that matches wins unless it sets `"stop_after_match": false`;
- a rule's actions run in order, and if one fails, the rest of that rule waits until it succeeds, so a "Removed" reply never goes out while the post is still up;
- each action runs once per item, and changing an action's settings runs it again;
- the app skips its own posts and comments, and other moderators' content;
- the hourly cap counts live actions over a rolling hour, and dry runs are never capped;
- reply templates take `{author}` `{subreddit}` `{permalink}` `{title}` `{url}` `{domain}` `{body}`, and `{{` or `}}` for a literal brace.

The defaults are the example rules with six turned on and the ban rule off:

| Rule | Default | Devvit events | Port |
| --- | --- | --- | --- |
| `blocked-domain` | on | new posts, edits, reports, AutoModerator filter | Close. The domain comes from the post URL, because Devvit has no `domain` field. The removal note is a second call after the removal, and if the note fails the post stays removed. |
| `brand-new-account` | on | new posts and comments, edits, reports, filter | Exact. Age and karma come from `reddit.getUserByUsername`, cached for an hour. A failed lookup retries in 30 seconds instead of matching. |
| `blocked-phrase` | on | new posts and comments, edits, reports, filter | Exact. Python's `(?i)` becomes the JavaScript `i` flag. |
| `many-reports` | on | `onPostReport`, `onCommentReport`, AutoModerator filter | Close. Each report re-reads the item's report count. Devvit has no mod queue event, so an item that enters the queue some other way is only seen when it gets a report. |
| `flair-question` | on | new posts, edits, reports, filter | Exact. |
| `acknowledge-ban-appeal` | on | `onModMail` | Close. The event has no message text, so the app loads the conversation and checks the subject and who sent the newest message, as the Python bot did. I couldn't confirm offline that `onModMail` fires for ban appeals. Check this during the dry run. |
| `short-ban-for-known-account` | off | new posts and comments | Exact when turned on. |

### What isn't ported

- **Actions** `nsfw`, `sfw`, `spoiler`, `unspoiler`, `sticky`, `contest_mode` and `suggested_sort`. A rule that uses one fails validation with a clear error.
- **Regex features JavaScript lacks.** Leading `(?i)`, `(?m)` and `(?s)` are converted, and `(?P<name>...)` too. Other inline flags, plus `\A` and `\Z`, are rejected when you save. Use `^` and `$`.
- **Settings with no meaning on Devvit:** `idle_sleep_seconds`, `queue_poll_*`, `delay_seconds`, `streams`, `startup` and the state and log paths. The app never works through a backlog at install time, so items from before the install are left alone, like `drain_*: false`.
- **Success records expire after 90 days.** The Python bot kept them forever. A report on an item older than that which the app already handled can run its rule again.

## Settings

These are per-community settings. A moderator edits them on the app's installation settings page for r/FC2_fans.

| Setting | Default | Meaning |
| --- | --- | --- |
| Dry run (log only) | **on** | Logs what Miku would do and changes nothing. A missing value also counts as on. |
| Hourly action cap | 120 | Live actions allowed in a rolling hour. 0 means no cap. |
| Ignore modmail older than (hours) | 48 | Stops the app answering old mail. 0 means no limit. |
| Rules (JSON) | the table above | Leave it blank to use the defaults. Use `[]` for no rules. |

Settings are checked when you save. If the saved rules still turn out invalid, the app logs `settings are invalid; doing nothing` and takes no action.

## Develop and test

You need Node 24.18 or newer.

```sh
cd devvit
npm install
npm test          # typecheck, lint, unit tests, build
```

`npm test` doesn't need a Reddit login. The tests cover the rule engine, settings, and the HTTP handler with Devvit's Redis, Reddit and scheduler clients replaced by in-memory fakes.

## Install on r/FC2_fans

Gourab runs these signed in as the Reddit account that owns `miku01-bot`.

1. Log in. It opens reddit.com to approve the CLI.

   ```sh
   npx devvit login
   npx devvit whoami
   ```

2. Upload the app. This builds `dist/server` and creates a private version.

   ```sh
   npx devvit upload
   ```

   An uploaded app that isn't published can only be installed in a community with fewer than 200 members. If r/FC2_fans is bigger, run `npx devvit publish` and wait for Reddit's review.

3. Try it in the community. Playtest installs the current code, reinstalls it when files change, and streams the logs.

   ```sh
   npx devvit playtest FC2_fans
   ```

   Or install the uploaded version with `npx devvit install FC2_fans miku01-bot`.

4. Watch the dry run. Post a test link to `bit.ly`, a title ending in `?`, a comment with "buy followers", and a modmail with "ban appeal" in the subject. Every expected action should show up as a `dry-run` line.

   ```sh
   npx devvit logs FC2_fans
   ```

## Go live

1. Read the dry-run log and check that every line is something you want.
2. Open the installation settings and turn **Dry run (log only)** off.
3. Keep `npx devvit logs FC2_fans` open for the first live actions. To stop it straight away, turn dry run back on or uninstall the app with `npx devvit uninstall FC2_fans miku01-bot`.

Dry-run records don't count as done, so an item seen during the dry run is handled for real if it triggers again after you go live.
