"""Reject interpreter modes that disable integrity assertions."""
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize('module', ['verify-agent-response-baseline', 'audit-final-coursework'])
def test_assertion_based_verifiers_refuse_optimized_python(module):
    """Fail before reading evidence if Python would discard assertions."""
    scripts = Path(__file__).resolve().parents[1] / 'scripts'
    result = subprocess.run(
        [sys.executable, '-B', '-O', '-S', '-c',
         'import importlib; importlib.import_module(' + repr(module) + ')'],
        cwd=scripts, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode != 0
    assert 'require assertions' in result.stderr
