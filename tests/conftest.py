"""Deliberate baseline failure for the disposable Jenkins merge-gate PR."""

import pytest


def pytest_sessionstart(session):
    """Abort original tests so Jenkins reports a real failure before any mutation."""
    raise pytest.UsageError("Intentional Jenkins merge-gate validation failure")
