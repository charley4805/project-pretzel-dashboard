"""Every Pretzel model column the routes query must exist on the model.

The dashboard maps a read-only subset of the Pretzel app's tables. When a
route references a column the subset doesn't declare, SQLAlchemy raises
AttributeError at request time, and the route's try/except turns it into an
empty 200, so the bug is silent in production. This test catches it at
build time instead.
"""
import re
from pathlib import Path

from app.models import pretzel

APP_DIR = Path(__file__).resolve().parent.parent / "app"
REF = re.compile(r"\b(Pretzel[A-Z]\w*)\.([a-z_]\w*)\b")


def _references():
    for path in APP_DIR.rglob("*.py"):
        if path.name == "pretzel.py" and path.parent.name == "models":
            continue
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            for model, attr in REF.findall(line):
                if hasattr(pretzel, model):
                    yield path.relative_to(APP_DIR.parent), lineno, model, attr


def test_routes_only_reference_mapped_columns():
    refs = list(_references())
    assert refs, "expected route code to query Pretzel models"
    missing = [
        f"{path}:{lineno} {model}.{attr}"
        for path, lineno, model, attr in refs
        if not hasattr(getattr(pretzel, model), attr)
    ]
    assert not missing, "unmapped columns: " + ", ".join(missing)
