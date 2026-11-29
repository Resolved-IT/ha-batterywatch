"""The schema copy in tests/schemas (for the standalone HACS repo) must equal the monorepo's protocol schemas."""

from pathlib import Path

import pytest

MONOREPO = Path(__file__).resolve().parents[3] / "docs" / "integrations" / "schemas"
COPY = Path(__file__).resolve().parent / "schemas"


@pytest.mark.skipif(not MONOREPO.is_dir(), reason="standalone repository: no monorepo schemas to compare with")
def test_schema_copy_is_current() -> None:
    originals = {p.name: p.read_text() for p in MONOREPO.glob("*.json")}
    copies = {p.name: p.read_text() for p in COPY.glob("*.json")}
    assert copies == originals, "copy docs/integrations/schemas/*.json to connectors/home-assistant/tests/schemas/"
