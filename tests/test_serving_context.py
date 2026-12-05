"""Exercise serving cutoffs and bound Silver input files with real local Parquet."""
import json
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace
import runpy
import sys

import pytest

from ml.protocol import PROTOCOL_SHA256


@pytest.fixture
def serving_case(tmp_path, monkeypatch):
    """Use DuckDB for Silver reads and substitute only the external Feast/Redis boundary."""
    duckdb = pytest.importorskip('duckdb')
    pytest.importorskip('pandas')
    pytest.importorskip('google.protobuf')
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE telemetry AS SELECT * FROM (VALUES
          ('P-001','failed',TIMESTAMP '2026-11-29 06:59:00',TIMESTAMP '2026-11-29 06:59:01','earlier'),
          ('P-001','operating',TIMESTAMP '2026-11-29 11:59:00',TIMESTAMP '2026-11-29 11:59:01','correct'),
          ('P-001','maintenance',TIMESTAMP '2026-11-29 13:59:00',TIMESTAMP '2026-11-29 13:59:01','later')
        ) AS t(machine_id, operating_status, event_ts, received_ts, event_id)
    """)
    part = tmp_path / 'silver/stg_telemetry/part.parquet'
    part.parent.mkdir(parents=True)
    con.execute('COPY telemetry TO ? (FORMAT PARQUET)', [str(part)])
    monkeypatch.setitem(sys.modules, 'feature_store.batch', SimpleNamespace(online_matches=lambda *a: {}))
    monkeypatch.setitem(sys.modules, 'feature_store.repository',
                        SimpleNamespace(register_batch=lambda *a: ('features', None), VIEW='view', SERVICE='features'))
    module = runpy.run_module('feature_store.serving')
    protocol = {'chronological_split': {'start_inclusive': '2026-10-01T00:00:00Z',
                  'observation_end_exclusive': '2026-12-01T00:00:00Z'},
                'source': {'manifest_sha256': 'source', 'machine_count': 1}, 'feature_allowlist': []}
    # The real query must run before any publication can be asserted.
    calls = []
    backend = SimpleNamespace(con=con, disconnect=lambda: None)
    store = SimpleNamespace(materialize=lambda **kwargs: calls.append(kwargs['end_date']),
                            get_online_features=lambda **kwargs: SimpleNamespace(proto=None))
    globals_ = module['run'].__globals__
    monkeypatch.setitem(globals_, 'load_protocol', lambda p: protocol)
    monkeypatch.setitem(globals_, 'create_store', lambda *a: (store, backend))
    monkeypatch.setitem(globals_, 'MessageToDict', lambda *a, **kw: {})
    report = tmp_path / 'batch.json'
    compact = tmp_path / 'machine_rolling.parquet'
    compact.write_bytes(b'bound feature data')
    compaction = tmp_path / 'compaction.json'
    compaction.write_text('{}', encoding='utf-8')
    report.write_text(json.dumps({'passed': True, 'protocol_sha256': PROTOCOL_SHA256,
                                  'compact_sha256': sha256(compact.read_bytes()).hexdigest(),
                                  'compaction_sha256': sha256(compaction.read_bytes()).hexdigest()}), encoding='utf-8')
    binding = tmp_path / 'input-binding.json'
    binding.write_text(json.dumps({'source_manifest_sha256': 'source', 'input_files': [
        {'path': 'silver/stg_telemetry/part.parquet', 'sha256': sha256(part.read_bytes()).hexdigest()}]}), encoding='utf-8')
    args = SimpleNamespace(protocol=None, cutoff='2026-11-29T12:00:00Z', batch_report=report, source_state=tmp_path,
                           input_binding=binding, silver=tmp_path, state=tmp_path / 'state')
    yield module['run'], args, part, calls
    con.close()


@pytest.mark.parametrize('cutoff', ['2026-11-29T12:00:00Z', '2026-11-29T14:00:00+02:00', '2026-11-29T07:00:00-05:00'])
def test_serving_context_uses_same_utc_instant(serving_case, cutoff):
    """Select the same arrived status when three offset spellings name one instant."""
    run, args, _, calls = serving_case
    args.cutoff = cutoff
    run(args)
    result = json.loads((args.state / 'context.json').read_text())
    assert result['machines']['P-001']['event_id'] == 'correct'
    assert result['machines']['P-001']['event_ts'] == '2026-11-29T11:59:00+00:00'
    assert calls == [datetime.fromisoformat('2026-11-29T12:00:00+00:00')]


@pytest.mark.parametrize('mismatch', ['extra', 'duplicate', 'missing'])
def test_bad_silver_inventory_is_rejected_before_materialization(serving_case, mismatch):
    """Reject unbound, repeated or missing physical parts before touching the online store."""
    run, args, part, calls = serving_case
    if mismatch == 'extra':
        part.with_name('extra.parquet').write_bytes(part.read_bytes())
    elif mismatch == 'duplicate':
        binding = json.loads(args.input_binding.read_text())
        binding['input_files'] *= 2
        args.input_binding.write_text(json.dumps(binding), encoding='utf-8')
    else:
        part.unlink()
    with pytest.raises(ValueError, match='inventory'):
        run(args)
    assert calls == []
    assert not args.state.exists()
