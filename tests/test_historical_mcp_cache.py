"""Check that historical cache claims require the exact source sealed by the archived CI run."""
import json
from hashlib import sha256

import pytest

from scripts import evidence_integrity


def captured_inputs():
    """Represent both cached manifests and their independently sealed inputs."""
    sources = {}
    files = {'services/mcp_tools/contracts.py': sha256(b'original module').hexdigest()}
    for name in ['mcp-quality', 'mcp-quality-native']:
        sources[f'docs/evidence/{name}/source/manifest.json'] = json.dumps({'files': files}).encode()
    sources['services/mcp_tools/contracts.py'] = b'original module'
    return sources


def test_historical_cache_binds_both_manifest_hashes():
    """Return the exact manifest identities used by the native CI cache receipt."""
    sources = captured_inputs()
    bindings = evidence_integrity.historical_mcp_cache_bindings(sources)
    assert bindings == {
        name: {'files': 1, 'manifest_sha256': sha256(sources[f'docs/evidence/{name}/source/manifest.json']).hexdigest()}
        for name in ['mcp-quality', 'mcp-quality-native']
    }


@pytest.mark.parametrize('change', ['replace', 'remove', 'empty_manifest'])
def test_historical_cache_rejects_different_or_incomplete_inputs(change):
    """An archived release cannot borrow a quality receipt for different executable bytes."""
    sources = captured_inputs()
    path = 'services/mcp_tools/contracts.py'
    if change == 'replace':
        sources[path] = b'different module'
    elif change == 'remove':
        del sources[path]
    else:
        sources['docs/evidence/mcp-quality/source/manifest.json'] = b'{"files":{}}'
    with pytest.raises(ValueError, match='Historical MCP'):
        evidence_integrity.historical_mcp_cache_bindings(sources)
