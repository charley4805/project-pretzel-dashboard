---
title: "Contracts, milestones and payments"
audience: public
status: draft
topic: product
owner: "owner to confirm"
source: "project-pretzel: app/services/contract_service.py, stripe_payment_service.py, held_funds_service.py"
updated: 2026-12-26
review_by: 2027-03-26
---
## How do contracts work?
A contract has a total amount, milestones, terms and electronic signatures. It is sent for review, then for signature. Contracts can be amended, cancelled by agreement, or disputed.

## How does milestone payment work?
1. The client funds the contract through Stripe. The contractor must first have a payout account set up.
2. The funds are held until a milestone is approved.
3. The contractor submits the milestone.
4. The client approves or rejects it. A rejection needs a written reason.
5. Approval releases the payment to the contractor. A retained amount can be held until the end.

Contracts can also be funded outside Pretzel, and then payment is settled outside the platform.

## What does Pretzel charge on contract payments?
[DECIDE: may this be stated publicly? New contracts set a 3.5% platform fee, taken from each milestone release.]

## What if the client does not respond to a milestone?
[DECIDE: is automatic approval live in production? It runs only when HELD_FUNDS_MODE is "on" and the contract sets a number of days.]

## What if there is a disagreement?
The client can send a fix request, and either side can open a dispute with a reason and evidence. Pretzel records the workflow but is not a party to the contract, does not arbitrate and does not certify legal compliance. If a contract is cancelled by agreement, unreleased funds paid through Stripe can be refunded to the payer.
