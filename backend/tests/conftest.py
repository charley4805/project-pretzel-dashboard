"""Shared test environment: template mode, no DB, and one known admin account."""
import os

os.environ["AGENT_ENABLE_LLM"] = "false"
os.environ.pop("DATABASE_URL", None)
os.environ.pop("AGENT_CONFIG_PATH", None)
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
