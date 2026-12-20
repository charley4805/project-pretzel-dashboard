"""
Offline eval for the writing agents: run the golden cases, score every draft, compare runs.

    python -m evals.run_evals                 # from backend/, needs Claude credentials
    python -m evals.run_evals --only social   # or: email
    python -m evals.run_evals --no-critic     # rules only (cheap smoke test)
    python -m evals.run_evals --baseline evals/reports/<earlier>.json

Each case is drafted by the real agent code (prompts, fact sheet, examples) and scored
by the same quality review that gates auto mode: deterministic rules plus the Claude
reviewer. The report (evals/reports/<timestamp>.json) keeps every draft, so two runs
can be compared side by side; with --baseline the summary prints the change.

Run it before and after any prompt, model or effort change. It costs real tokens:
about two Claude calls per case (draft + review), twelve cases by default. Nothing is
persisted to the dashboard's state: the run is in memory only, and lead research
stays off unless --research is given (it would fetch real websites).

Exit code 1 when the pass rate is under --min-pass (default 0.75), so it can gate CI
on a machine that has credentials.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

HERE = Path(__file__).resolve().parent


def _isolate_state() -> None:
    """In-memory only: an eval must never write to the dashboard's real state files."""
    for key in list(os.environ):
        if key.endswith("_STATE_PATH") or key in ("AGENT_CONFIG_PATH", "VAULT_PATH", "DATABASE_URL"):
            os.environ.pop(key)
    os.environ["LEAD_RESEARCH"] = "false"  # only --research turns it on, whatever the shell says
    os.environ.setdefault("SOCIAL_AUTOPILOT_LOOP", "false")
    os.environ.setdefault("ORCHESTRATOR_LOOP", "false")


def load_cases(path: Path = HERE / "cases.json") -> Dict[str, List[Dict[str, Any]]]:
    return json.loads(path.read_text())


async def _social_case(case: Dict[str, Any], critic: bool) -> Dict[str, Any]:
    from app.agents import review, runtime
    from app.agents.config import store as config_store

    cfg = config_store.get("social")
    post = await runtime.generate_post(case["brief"], case["platforms"], case.get("type", "educational"), None,
                                       cfg=cfg, dry_run=True, origin="eval")
    result = await review.review_post(post, cfg, critic_on=critic)
    return {"id": case["id"], "kind": "social", "draft": post["variants"], "source": post.get("source"),
            "review": result}


async def _email_case(case: Dict[str, Any], critic: bool) -> Dict[str, Any]:
    from app.agents import review, sales_ops, store

    lead = {"id": f"eval-{case['id']}", "stage": "qualified", **case["lead"]}
    store.LEADS[lead["id"]] = lead
    for i, h in enumerate(case.get("history") or [], start=1):
        sales_ops.MESSAGES.append({"id": f"eval-{case['id']}-h{i}", "leadId": lead["id"], "to": lead["email"],
                                   "touch": i, "subject": h["subject"], "body": h["body"], "status": "sent",
                                   "sentAt": store.now().isoformat(), "threadId": f"t-{case['id']}"})
    c = sales_ops.cfg()
    msg = await sales_ops.draft_email(lead, c=c)
    result = await review.review_email(msg, lead, c, sales_ops._history(lead), critic_on=critic)
    return {"id": case["id"], "kind": "email", "draft": {"subject": msg["subject"], "body": msg["body"]},
            "source": msg.get("source"), "research": (lead.get("research") or {}).get("status"), "review": result}


async def run(cases: Dict[str, List[Dict[str, Any]]], *, critic: bool = True, only: Optional[str] = None,
              concurrency: int = 3) -> Dict[str, Any]:
    from app.agents import sales_ops

    sales_ops.config_store.update("leadgen", {"outreach": {"postalAddress": "Eval only, not sent"}})
    sem = asyncio.Semaphore(concurrency)

    async def guarded(fn, case):
        async with sem:
            try:
                return await fn(case, critic)
            except Exception as exc:  # noqa: BLE001 - one broken case is a result, not a crash
                return {"id": case["id"], "kind": fn.__name__.strip("_").split("_")[0], "error": f"{type(exc).__name__}: {exc}"}

    jobs = []
    if only in (None, "social"):
        jobs += [guarded(_social_case, c) for c in cases.get("social", [])]
    if only in (None, "email"):
        jobs += [guarded(_email_case, c) for c in cases.get("email", [])]
    results = await asyncio.gather(*jobs)
    return {"at": dt.datetime.now(dt.timezone.utc).isoformat(), "critic": critic, "results": results,
            "summary": summarize(results)}


def summarize(results: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for kind in ("social", "email"):
        rows = [r for r in results if r.get("kind") == kind]
        if not rows:
            continue
        scored = [r for r in rows if "review" in r]
        scores = [r["review"]["critic"]["score"] for r in scored if r["review"].get("critic")]
        issues: Dict[str, int] = {}
        for r in scored:
            for i in r["review"]["ruleIssues"]:
                key = i.split(":")[0].split("(")[0].strip()
                issues[key] = issues.get(key, 0) + 1
        out[kind] = {"cases": len(rows), "errors": len(rows) - len(scored),
                     "passed": sum(1 for r in scored if r["review"]["passed"]),
                     "passRate": round(sum(1 for r in scored if r["review"]["passed"]) / len(rows), 3),
                     "avgScore": round(sum(scores) / len(scores), 1) if scores else None,
                     "templateDrafts": sum(1 for r in scored if r.get("source") != "claude"),
                     "ruleIssues": dict(sorted(issues.items(), key=lambda kv: -kv[1]))}
    total = [r for r in results]
    out["overall"] = {"cases": len(total),
                      "passRate": round(sum(1 for r in total if r.get("review", {}).get("passed")) / len(total), 3)
                      if total else None}
    return out


def _print(report: Dict[str, Any], baseline: Optional[Dict[str, Any]]) -> None:
    for r in report["results"]:
        if "error" in r:
            print(f"  ERROR  {r['id']}: {r['error']}")
            continue
        rv = r["review"]
        score = rv["critic"]["score"] if rv.get("critic") else "-"
        print(f"  {'PASS ' if rv['passed'] else 'HOLD '} {r['id']:<20} score {score:<4} {'; '.join(rv['issues'][:2])[:110]}")
    print()
    for kind, s in report["summary"].items():
        line = f"{kind:<8} " + json.dumps(s)
        if baseline and kind in baseline.get("summary", {}):
            b = baseline["summary"][kind]
            d_pass = (s.get("passRate") or 0) - (b.get("passRate") or 0)
            line += f"   Δ pass {d_pass:+.0%}"
            if s.get("avgScore") is not None and b.get("avgScore") is not None:
                line += f"  Δ score {s['avgScore'] - b['avgScore']:+.1f}"
        print(line)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", choices=["social", "email"])
    parser.add_argument("--no-critic", action="store_true", help="rules only, no Claude review")
    parser.add_argument("--research", action="store_true", help="let lead research fetch real websites")
    parser.add_argument("--baseline", type=Path, help="an earlier report to compare against")
    parser.add_argument("--cases", type=Path, default=HERE / "cases.json")
    parser.add_argument("--min-pass", type=float, default=0.75)
    args = parser.parse_args(argv)

    _isolate_state()
    if args.research:
        os.environ["LEAD_RESEARCH"] = "true"
    sys.path.insert(0, str(HERE.parent))
    from app.agents.llm import get_llm

    if not get_llm().available:
        print(f"Claude is not available: {get_llm().status().get('reason')}", file=sys.stderr)
        return 2
    report = asyncio.run(run(load_cases(args.cases), critic=not args.no_critic, only=args.only))
    out = HERE / "reports" / f"{dt.datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(report, indent=2, default=str))
    baseline = json.loads(args.baseline.read_text()) if args.baseline else None
    _print(report, baseline)
    print(f"\nReport: {out}")
    return 0 if (report["summary"]["overall"]["passRate"] or 0) >= args.min_pass else 1


if __name__ == "__main__":
    raise SystemExit(main())
