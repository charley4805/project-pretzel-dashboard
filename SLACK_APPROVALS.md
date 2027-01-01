# The agents in Slack

On first run the backend creates four private channels and invites you:

| Channel | What arrives |
|---|---|
| `#pretzel-social` | every draft with **Approve**, **Edit**, **Reject**; X mentions and LinkedIn comments with a drafted reply; publish failures |
| `#pretzel-sales` | cold email paused or blocked; drafts waiting |
| `#pretzel-support` | tickets waiting over a day for a reply |
| `#pretzel-daily` | the orchestrator's end-of-day check-in, goal and system problems |

```
draft ──▶ card in Slack ──▶ Approve ─▶ next free posting slot ─▶ publisher
                            Edit    ─▶ editor popup ─▶ saved, card redrawn (not yet approved)
                            Reject  ─▶ discarded
```

## Setup (about 10 minutes)

1. **Create the app.** <https://api.slack.com/apps> → *Create New App* → *From a manifest*, pick your
   workspace and paste this, with your backend's address in `request_url`:

   ```yaml
   display_information:
     name: Pretzel Approvals
   features:
     bot_user:
       display_name: Pretzel Approvals
   oauth_config:
     scopes:
       bot: [chat:write, groups:write, groups:read]
   settings:
     interactivity:
       is_enabled: true
       request_url: https://project-pretzel-dashboard-production.up.railway.app/api/hooks/slack/interactions
   ```

2. **Install** it to the workspace (*Install App*).
3. **Set three variables** on the Railway backend service:

   | Variable | Where to find it |
   |---|---|
   | `SLACK_BOT_TOKEN` | *OAuth & Permissions* → Bot User OAuth Token (`xoxb-…`) |
   | `SLACK_SIGNING_SECRET` | *Basic Information* → App Credentials |
   | `SLACK_APPROVER_IDS` | your Slack profile → ⋮ → *Copy member ID* (`U…`), comma-separated for several |

After the redeploy the channels appear within a minute, and open drafts follow (five every 30 seconds
if there is a backlog). Alerts move from `ALERT_WEBHOOK_URL` to the new channels; the webhook stays
as the fallback if the bot can't post.

To use a channel you already have, set `SLACK_CHANNEL_SOCIAL`, `_SALES`, `_SUPPORT` or `_DAILY` to
its ID and `/invite` the bot to it.

The check-in is sent once a day after `CHECKIN_HOUR` in the orchestrator's check-in time zone.
It is one-way: replies in Slack are not read.

## Reply requests (X mentions and LinkedIn comments)

Every 15 minutes the Engagement agent looks for people talking to us, drafts an answer and posts a card:

| Network | Buttons | What happens |
|---|---|---|
| X | **Send reply**, Edit, Dismiss | Send posts it on X as our account |
| LinkedIn | **Open on LinkedIn**, Mark replied, Edit, Dismiss | You paste the reply on LinkedIn, then press Mark replied |

LinkedIn's API doesn't let an app read the comments on a member's posts, so they are read from the
emails LinkedIn sends about them. Two things have to be true:

1. LinkedIn emails you about comments: *Settings → Notifications → Posting and commenting → Email*.
2. Those emails reach the Gmail account behind `GMAIL_REFRESH_TOKEN`. If your LinkedIn address is a
   different mailbox, add a filter there: from `linkedin.com` → forward to the connected one.

If an email leaves out the comment itself, the card has **Add comment**: paste it and the agent drafts
from it. Cards are only made for items under 7 days old. `GMAIL_LINKEDIN_QUERY=off` turns this off.

## Behaviour worth knowing

- A scheduled card has **Cancel post**; it works until publishing starts.
- With `LINKEDIN_TOKEN_EXPIRES_AT` set, `#pretzel-social` warns you a week before the token expires.
- A problem is announced once, then every `ALERT_REMINDER_DAYS` (7) until it is fixed.
- If LinkedIn rejects the access token, cards say so and drop Approve until a working token is in place.
- The Slack check-in leads with what needs fixing and why posts failed; the dashboard has the full report.

- Each card says what Approve will do. **Dry run** means nothing is sent: turn a channel on under
  Settings → Social Agent → Publishing channels.
- Approving or rejecting in the dashboard updates the Slack card too.
- If the text changed after a card was drawn, the click is refused and the card is redrawn.
- A post that *may* already be live (the network didn't answer) gets no Approve button.
- Only the listed member IDs can use the buttons, but everyone in the channel can read the drafts.
- One backend replica is assumed, as for the rest of the social queue.

## If something is wrong

| Symptom | Cause |
|---|---|
| No channels or cards | A variable is missing (the startup log names it), a scope is missing (`missing_scope` in the log: add it, reinstall the app), or a channel with that name already exists without the bot |
| Button shows a warning triangle | Request URL wrong, or `SLACK_SIGNING_SECRET` doesn't match (403 in the log) |
| "You're not on the approver list" | Your member ID isn't in `SLACK_APPROVER_IDS` |
