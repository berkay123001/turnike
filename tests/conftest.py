"""Suite-wide guards."""
from __future__ import annotations

import pytest

from gate import flow_state


@pytest.fixture(autouse=True)
def trusted_state_in_tmp(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test gets its own trusted root (2026-10-20, external audit): the flow's gate stages write their
    authoritative copies to /tmp/turnike-trusted/state, and without this a stage run by one test would leave a
    record there for another test to read as its own (seen: an entry ALLOW leaked into the summary test)."""
    monkeypatch.setenv(flow_state.ROOT_ENV, str(tmp_path / "turnike-trusted"))
    monkeypatch.delenv(flow_state.STATE_ENV, raising=False)
