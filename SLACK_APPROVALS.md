# Approving social posts from Slack

Every open draft appears in a Slack channel with **Approve**, **Edit** and **Reject** buttons.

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
       bot: [chat:write]
   settings:
     interactivity:
       is_enabled: true
       request_url: https://project-pretzel-dashboard-production.up.railway.app/api/hooks/slack/interactions
   ```

2. **Install** it to the workspace (*Install App*).
3. **Invite the bot** to a private channel: `/invite @Pretzel Approvals`.
4. **Set four variables** on the Railway backend service:

   | Variable | Where to find it |
   |---|---|
   | `SLACK_BOT_TOKEN` | *OAuth & Permissions* → Bot User OAuth Token (`xoxb-…`) |
   | `SLACK_SIGNING_SECRET` | *Basic Information* → App Credentials |
   | `SLACK_APPROVAL_CHANNEL` | channel name → *View channel details* → Channel ID at the bottom (`C…`) |
   | `SLACK_APPROVER_IDS` | your Slack profile → ⋮ → *Copy member ID* (`U…`), comma-separated for several |

After the redeploy, open drafts appear within a minute, five every 30 seconds if there is a backlog.
`ALERT_WEBHOOK_URL` alerts keep working as before.

## Behaviour worth knowing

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
| No cards | A variable is missing (the startup log names it), or the bot isn't in the channel (`not_in_channel` in the log) |
| Button shows a warning triangle | Request URL wrong, or `SLACK_SIGNING_SECRET` doesn't match (403 in the log) |
| "You're not on the approver list" | Your member ID isn't in `SLACK_APPROVER_IDS` |
