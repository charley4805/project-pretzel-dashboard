import os

# Every test module talks to the admin API the way the dashboard proxy does.
TEST_ADMIN_TOKEN = "t" * 40
os.environ["ADMIN_API_TOKEN"] = TEST_ADMIN_TOKEN
os.environ.pop("ADMIN_AUTH_DISABLED", None)
ADMIN_HEADERS = {"Authorization": f"Bearer {TEST_ADMIN_TOKEN}", "X-Admin-Email": "ops@projectpretzel.org"}
