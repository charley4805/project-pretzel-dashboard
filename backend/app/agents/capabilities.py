"""
What the Pretzel app does today, so public posts and replies stay about the product.

A post earns its place by taking a situation from a real job and showing how Pretzel handles it. General
construction advice the app can't back up sends people to a product that doesn't do what they just read.
So the writer names the capability each draft rests on, and anything the app can't do yet is reported as
a product gap for a person to decide on: change the draft, or build it.

The rule for posts: each one rests on something Pretzel does. The only exception is a feature question
(post type FEATURE_QUESTION), which says plainly that Pretzel doesn't do something yet and asks readers
what they would need. A draft that breaks the rule is rewritten once, and can't be approved until a
person edits it if it still does.

CAN and CANNOT were read from the project-pretzel code on CHECKED. Update them in the same week a
feature ships. The company fact sheet (Settings → Company facts) is separate and adds to this.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

CHECKED = "2027-01-02"
NONE = "none"
FEATURE_QUESTION = "feature_question"

CAN: Dict[str, str] = {
    "scheduling": "Schedule activities from a built-in catalog or your own, set dates, assign people, link "
                  "dependencies and see a Gantt view. An activity can be paused with a recorded reason.",
    "completion_approval": "The person doing the work submits an activity as complete; it is then approved or rejected.",
    "contracts": "Contracts with a total amount, milestones, terms and electronic signatures. They can be amended, "
                 "cancelled by agreement or disputed.",
    "milestone_payments": "Contract payments split by milestone: the contractor submits a milestone, the client "
                          "approves or rejects it, and only an approved milestone can be paid.",
    "retainage": "A retainage amount on a contract. Releasing it through Pretzel is blocked while there are open "
                 "disputes, pending fix requests or unpaid milestones.",
    "retainage_hold": "The client can list closeout papers in a contract that has retainage. It is optional and agreed "
                      "before signing. The papers go on the closeout checklist once both sides sign, and the retainage "
                      "can't be released through Pretzel until each one is uploaded, accepted or marked not needed. The "
                      "client can send a paper back with a reason, or turn the hold off. Many states limit how long "
                      "retainage can be kept, and the hold doesn't change that.",
    "lien_waivers": "Request a conditional or unconditional lien waiver for a milestone or the retainage. The contractor "
                    "gets an email and up to three reminders and uploads the signed copy as a PDF, phone photos, a "
                    "scan or a Word file; several files become one PDF. The client accepts it or sends it back with "
                    "a reason. An unconditional waiver for a payment made through Pretzel can't be requested or "
                    "uploaded until that payment has gone out. Optional, off by default and agreed in the "
                    "contract before signing: "
                    "payment through Pretzel waits until a signed conditional waiver is uploaded.",
    "supplier_waivers": "The client or the contractor can list the contractor's suppliers, subs and equipment rental "
                        "companies on a contract and keep track of their lien waivers too. Those companies need no "
                        "Pretzel account: the contractor gets the email and up to three reminders, collects the signed "
                        "copies and uploads them, and the client accepts each one or sends it back with a reason. If "
                        "the contract holds payment for the contractor's own waiver, Pretzel also asks for each "
                        "listed company's conditional waiver when a payment comes up and the unconditional one after "
                        "a payment made through Pretzel has gone out. A missing supplier waiver never holds a payment.",
    "closeout_checklist": "A checklist per project of the closeout papers it needs, such as warranties, manuals, permits "
                          "and as-builts. Each item can have a person and a due date. One button emails each person what "
                          "they owe, with up to three reminders. They upload the file, and a manager accepts it or sends "
                          "it back with a reason. Starts from a suggested list; what a job needs is up to the contract.",
    "punch_list": "A numbered punch list per project. A project owner, co-owner or owner's assistant adds each item with "
                  "a place, photo, person and due date. One button emails each person everything they have to fix, with "
                  "up to three reminders. They mark an item fixed, with a photo if they like, and a manager accepts it "
                  "or sends it back with a reason. Everyone on the project can see the list and save it as a PDF, "
                  "with or without photos, filtered by person or status, with a line to sign off on.",
    "punch_list_hold": "A contract with retainage can also hold it for punch list items. It is optional and agreed before "
                       "signing. The client, who has to manage the project in Pretzel, picks which of the contractor's "
                       "punch list items count, until 14 days after the last milestone is approved. The retainage can't "
                       "be released through Pretzel until each one is marked fixed, accepted or taken off. The client "
                       "can send an item back with a reason, or turn the hold off. Many states limit how long retainage "
                       "can be kept, and the hold doesn't change that.",
    "fix_requests": "The client can send a fix request, with a reason, on a contract milestone.",
    "change_orders": "Change orders that go from draft to submitted to approved or rejected, with notes and photos, "
                     "linked to activities and a contract.",
    "budgets": "Project budgets with line items and cost codes, forecast against actual.",
    "estimates": "Estimates drafted by AI from a job description, which you edit, finalize and email to a client to "
                 "respond to. AI prices are a starting point to check.",
    "materials_and_bids": "Material lists (with Excel import), invoices and subcontractor bid forms.",
    "documents": "Files stored with the project they belong to: plans, signed change orders, photos. "
                 "Uploading a contract or scope of work can produce a suggested task plan.",
    "messaging": "Messages inside each project, with attachments and read receipts.",
    "site_tracking": "Daily progress updates, and check-in and check-out times for people on site.",
    "calculators": "Trade calculators for carpentry, plumbing, masonry, electrical, drywall, roofing and general work.",
    "ai_assistant": "An AI assistant that answers questions about your project or all your projects.",
}

CANNOT: List[str] = [
    "lien waiver forms or signing: Pretzel doesn't supply state forms, check the wording or notarize, and waivers are "
    "signed outside it",
    "holding a payment for a supplier's missing lien waiver, or contacting suppliers: the contractor collects theirs",
    "knowing which suppliers worked on a job or whether they were paid: it only tracks the ones someone lists",
    "checking the amount or through date on a waiver",
    "holding payments made outside Pretzel, such as checks or Zelle, for a missing waiver, closeout paper or punch "
    "list item",
    "holding a milestone payment for closeout papers, or adding papers to the retainage hold after signing",
    "deciding which closeout papers a contract or city requires",
    "holding a milestone payment for open punch list items, or turning on the punch list hold after signing",
    "homeowners adding punch list items (they can see the list and save it as a PDF)",
    "tracking warranty periods or claims (the warranty papers themselves can be collected)",
    "server-verified GPS check-in",
]

WRITER_RULES = """How every post and reply stays about Pretzel:
- Start from a situation on a real job, then show how one thing from the "does today" list handles it. If you took
  Pretzel out and nothing was lost, it is the wrong post.
- Every step or tip you give must be something the reader can do in Pretzel as listed. No general advice that
  Pretzel can't help with.
- Never say or imply Pretzel does anything on the "does not do" list, or anything on neither list. Don't promise it
  is coming.
- If the topic needs something Pretzel doesn't do, write about the closest thing it does do and name what was
  missing in productGap.
- In a reply, if Pretzel doesn't do what they asked about, say so plainly and ask what they would need it to do."""

FEATURE_RULES = """This post is a feature question, the one kind of post about something Pretzel doesn't do:
- Pick one missing feature: the one closest to the brief, from the "does not do" list if it fits.
- Start from the job-site situation where it is missed. Say plainly that Pretzel doesn't do this yet, and mention the
  closest thing it does today if that helps.
- End with one specific question about how readers handle it now or what they would need. Ask for an answer in the
  comments, never for votes or likes.
- Never say or hint that it is planned, being built or coming, and give no date.
- Every variant must do this on its own. Name the missing feature in productGap."""

FIELDS: Dict[str, Any] = {
    "capability": {"type": "string", "enum": [*CAN, NONE],
                   "description": "The capability the text rests on; none if it isn't about anything Pretzel does"},
    "productGap": {"type": "string", "description": "What the topic or question needed that Pretzel doesn't do yet, "
                                                    "in under 15 words. Empty if nothing."},
}


def render() -> str:
    return ("What the Pretzel app does today (confirmed in the code; you may state these):\n"
            + "\n".join(f"- {k}: {v}" for k, v in CAN.items())
            + "\n\nWhat Pretzel does not do:\n" + "\n".join(f"- {x}" for x in CANNOT))


def rules() -> str:
    return f"{render()}\n\n{WRITER_RULES}"


def read(data: Dict[str, Any]) -> Dict[str, Any]:
    """The two FIELDS out of a model's answer, to keep on the post or reply."""
    capability = data.get("capability")
    return {"capability": capability if capability in CAN or capability == NONE else None,
            "productGap": " ".join(str(data.get("productGap") or "").split())[:200] or None}


_ADMITS = re.compile(r"\b(?:doesn|don|can|isn|hasn|haven)['’]t\b|\b(?:does not|do not|cannot|not yet)\b", re.I)


def issues(item: Dict[str, Any]) -> List[str]:
    """How this draft breaks the rule. Empty for drafts nobody labelled: older ones, and text a person edited."""
    if item.get("type") == FEATURE_QUESTION:
        if item.get("capability") is None and not item.get("productGap"):
            return []
        texts = list((item.get("variants") or {}).values())
        out = [] if item.get("productGap") else ["Doesn't name the missing feature it asks about"]
        if not all("?" in t for t in texts):
            out.append("A feature question has to ask readers something")
        if not all(_ADMITS.search(t) for t in texts):
            out.append("Doesn't say that Pretzel can't do this yet")
        return out
    out = []
    if item.get("capability") == NONE:
        out.append("Not about anything Pretzel does")
    if item.get("productGap"):
        out.append(f"Pretzel doesn't do this yet: {item['productGap']}")
    return out
