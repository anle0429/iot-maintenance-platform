"""Reject source-consistent but semantically contradictory MCP receipts without invoking live services."""
from hashlib import sha256
from pathlib import Path
import importlib.util
import json
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
SPEC = importlib.util.spec_from_file_location('verify_mcp_tools', ROOT / 'scripts/verify-mcp-tools.py')
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


class McpEvidenceTests(unittest.TestCase):
    """Distinguish recorded tool success, raw quality failure and full agent completion."""
    def test_original_capsule_accepts_only_its_recorded_scope(self):
        """Native MCP deployment/load may pass while mutation remains explicitly unsuccessful."""
        result = CHECKER.verify()
        self.assertTrue(result['passed'])
        self.assertEqual(result['native_mcp_calls'], 24)
        self.assertEqual(result['locust_requests'], 2658)
        self.assertFalse(result['initial_mutation_gate_passed'])
        self.assertFalse(result['expanded_mutation_gate_passed'])
        self.assertEqual(result['expanded_mutation_score_percent'], 100 * 594 / 945)
        self.assertEqual(result['as_run_source_git_commit'], '19d24088e9513f39f9693eeb6baa6724e4184dad')

    def test_changed_prediction_trace_is_rejected(self):
        """Even after bypassing byte-integrity checks, a different machine in the prediction cannot pass the oracle."""
        self.reject_change('success/native/retrieval-probe.stdout', 'prediction', 'prediction trace')

    def test_claimed_successful_mutation_gate_is_rejected(self):
        """A relabeled passed flag cannot turn 531/945 detected mutants into an accepted mutation gate."""
        for name, reason in [
            ('initial-mutation/native/proof/result/verification.json', 'initial mutation result'),
            ('quality-final/native/verification.json', 'expanded mutation result'),
        ]:
            with self.subTest(receipt=name):
                self.reject_change(name, 'mutation', reason)

    def test_rehashed_source_cannot_replace_recorded_deployment(self):
        """Reject a source change even if the modified packet contains its new hash."""
        self.reject_change('success/source/tree/infra/charts/iot-mcp/templates/workload.yaml',
                           'source', 'as-run source differs from immutable Git')

    def reject_change(self, name, kind, reason):
        """Change one copied semantic receipt while retaining the independent source and count checks."""
        with tempfile.TemporaryDirectory() as directory:
            copied = Path(directory) / 'capsule'
            shutil.copytree(ROOT / 'docs/evidence/mcp-tools', copied)
            path = copied / name
            if kind == 'source':
                raw = path.read_bytes() + b'\n# altered captured workload\n'
                path.write_bytes(raw)
                seal = copied / 'success/source/manifest.json'
                value = json.loads(seal.read_bytes())
                value['files'][name.removeprefix('success/source/tree/')] = sha256(raw).hexdigest()
                seal.write_text(json.dumps(value), encoding='utf-8')
            else:
                value = json.loads(path.read_bytes())
                if kind == 'mutation':
                    value['passed'] = True
                else:
                    response = value['calls'][2]['response']['content'][0]
                    data = json.loads(response['text']); data['feature_trace']['machine_id'] = 'P-002'
                    response['text'] = json.dumps(data)
                path.write_text(json.dumps(value), encoding='utf-8')
            with patch.object(CHECKER, 'capsule', return_value=(copied, 745)):
                with self.assertRaisesRegex(AssertionError, reason):
                    CHECKER.verify()
