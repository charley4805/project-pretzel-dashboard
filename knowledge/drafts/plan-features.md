---
title: "What each plan includes"
audience: public
status: draft
topic: pricing
owner: "owner to confirm"
source: "project-pretzel: app/subscription/tier_config.py"
updated: 2026-12-26
review_by: 2027-03-26
---
## Which features come with which plan?
| Feature | Lite | Base Pass | Base Pro | Power Pass | Power Pro | Group plans |
| --- | --- | --- | --- | --- | --- | --- |
| Calculators | Yes | Yes | Yes | Yes | Yes | Yes |
| Budgeting | One budget template | One budget template | Full | Full | Full | Full |
| Calendar | No | No | Yes | Yes | Yes | Yes |
| Project dashboard | No | No | Yes | Yes | Yes | Yes |
| AI assistant | No | No | 100 messages a month | 500 messages a month | 500 messages a month | 500 messages a month |
| Data export | No | No | No | Yes | Yes | Yes |

## What can someone invited to my project do without paying?
Invited members can join a project for free. They cannot create their own projects, and they get calculators and read-only scheduling, without the AI assistant or the dashboard.

[OWNER NOTE] These limits come from the app's plan table. In the code, the AI, dashboard, calendar and budgeting limits are checked in the app's screens and in separate subscription endpoints, but I found no plan check on the assistant endpoints themselves. Confirm the message caps are what you want to promise, then delete this paragraph.
