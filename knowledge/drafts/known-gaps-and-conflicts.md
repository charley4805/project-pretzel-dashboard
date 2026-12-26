---
title: "Known conflicts between the site, terms and code (team)"
audience: internal
status: draft
topic: ops
owner: "owner to confirm"
source: "code review of the three repositories, 2026-12-26"
updated: 2026-12-26
review_by: 2027-03-26
---
## What must not be promised until it is resolved?
- GPS check-in: the app checks the device is within 75 m of a mapped project, in the browser only. The server does not verify it and no location is saved, so it is not evidence in a dispute.
- Add-ons: the Knot support FAQ says storage, manager seats and AI credit packs can be bought in Account Settings; checkout refuses add-ons as not yet available.
- Refunds: the terms and the approved refund article mention annual plans, which are not sold, and the article says money returns "within 7" without a unit.
- Public article "Plans, billing cycle & upgrades" ends with a team-only note about Stripe price IDs, and lists add-ons as buyable.
- Public article "Exporting data" has an unfinished sentence about full project export.
- Group trial: the pricing page says Group Power; the app's plan table and the beta activation grant Group Base.
- Languages: the pricing page picker and the app support different sets.
- Plan limits: AI, dashboard, calendar and budgeting limits have no plan check that I found on the feature endpoints themselves.
- Contractor verification is manual (confirmed by the owner, 2026-12-26): no screen or endpoint in the code sets the verified flags.
