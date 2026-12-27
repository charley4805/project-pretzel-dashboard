"""Shared test environment: template mode, no DB, and one known admin account."""
import os

os.environ["AGENT_ENABLE_LLM"] = "false"
os.environ.pop("DATABASE_URL", None)
os.environ.pop("AGENT_CONFIG_PATH", None)
for _k in ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET", "GMAIL_REFRESH_TOKEN", "SUPPORT_STATE_PATH",
           "X_CLIENT_ID", "X_CLIENT_SECRET", "X_OAUTH_STATE_PATH", "PUBLIC_API_URL"):
    os.environ.pop(_k, None)  # tests opt in to Gmail with a fake service
os.environ.update(
    ADMIN_EMAIL="Admin@Example.com",
    ADMIN_PASSWORD="correct horse",
    AUTH_SECRET="s" * 40,
    AUTH_COOKIE_SECURE="false",  # TestClient talks plain http
)

# Background loops off: tests drive ticks themselves.
os.environ["SOCIAL_AUTOPILOT_LOOP"] = "false"
os.environ["ORCHESTRATOR_LOOP"] = "false"
os.environ.pop("ORCHESTRATOR_STATE_PATH", None)
for _k in ("SPEND_STATE_PATH", "AGENT_RUNS_PATH", "AGENT_MONTHLY_BUDGET_USD", "AGENT_DAILY_BUDGET_USD", "AGENT_BUDGET_SOFT"):
    os.environ.pop(_k, None)
# Never fetch real websites from tests; research tests opt in and fake the fetch.
os.environ["LEAD_RESEARCH"] = "false"
os.environ.pop("FACTS_STATE_PATH", None)
# Older tests pin the plain rotation; learning tests switch it on and reset its state.
os.environ["AGENT_LEARNING"] = "false"
os.environ.pop("LEARNING_STATE_PATH", None)
os.environ.pop("TWITTER_BEARER_TOKEN", None)


def make_conversation(cid: str, text: str, priority: str = "medium", name: str = "Test Customer"):
    """Nothing is seeded any more; tests that need a ticket create one."""
    from app.agents import store

    store.CONVERSATIONS[cid] = {
        "id": cid, "userName": name, "email": f"{cid}@example.com", "plan": "Pro", "status": "active",
        "priority": priority, "tags": [], "unread": 1, "ticketNumber": f"#{cid}", "lastMessage": text[:80],
        "updatedAt": store.now(), "messages": [{"id": f"m-{cid}", "type": "customer", "content": text}],
    }
    return store.CONVERSATIONS[cid]
