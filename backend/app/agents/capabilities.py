"""
What the Pretzel app does today, so public posts and replies stay about the product.

A post earns its place by taking a situation from a real job and showing how Pretzel handles it. General
construction advice the app can't back up sends people to a product that doesn't do what they just read.
So the writer names the capability each draft rests on, and anything the app can't do yet is reported as
a product gap for a person to decide on: change the draft, or build it.

CAN and CANNOT were read from the project-pretzel code on CHECKED. Update them in the same week a
feature ships. The company fact sheet (Settings → Company facts) is separate and adds to this.
"""
from __future__ import annotations

from typing import Any, Dict, List

CHECKED = "2027-01-01"
NONE = "none"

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
    "lien_waivers": "Request a conditional or unconditional lien waiver for a milestone or the retainage. The contractor "
                    "gets an email and up to three reminders and uploads the signed copy; the client accepts it or "
                    "sends it back with a reason. Optional, off by default and agreed in the contract before signing: "
                    "payment through Pretzel waits until a signed conditional waiver is uploaded.",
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
    "holding payments made outside Pretzel, such as checks or Zelle, for a missing waiver",
    "a document checklist: files have no type and no requested, received or missing status",
    "an item-by-item punch list (punch work can be scheduled as an activity)",
    "warranty tracking",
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
  missing in productGap."""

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


def issues(item: Dict[str, Any]) -> List[str]:
    """Why a person should look at this draft. Empty for drafts written before this was recorded."""
    out = []
    if item.get("capability") == NONE:
        out.append("Not about anything Pretzel does")
    if item.get("productGap"):
        out.append(f"Pretzel doesn't do this yet: {item['productGap']}")
    return out
