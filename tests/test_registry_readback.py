"""Check the incremental registry admission boundary without an MLflow server."""
from hashlib import sha256
from types import SimpleNamespace
import json
import runpy
import sys

import pytest


@pytest.mark.parametrize('fault', ['nan', 'infinity', 'short', 'different', None])
def test_registry_scores_must_match_before_alias_changes(tmp_path, monkeypatch, fault):
    """Only an aligned finite readback may update the alias and write a success receipt."""
    pd = pytest.importorskip('pandas')
    pa = pytest.importorskip('pyarrow')
    import pyarrow.parquet as pq

    fields = list('abcdefgh')
    sample = pd.DataFrame({**{name: [0.] * 200 for name in fields}, 'risk_score': [.5] * 200})
    scores = [.5] * 200
    if fault == 'short':
        scores.pop()
    elif fault:
        scores[-1] = {'nan': float('nan'), 'infinity': float('inf'), 'different': .9}[fault]
    restored = pd.DataFrame({'risk_score': scores})
    changes = []
    tags = {'data_version': 'dataset', 'locations_sha256': 'locations'}
    client = SimpleNamespace(
        get_run=lambda _: SimpleNamespace(info=SimpleNamespace(status='FINISHED'), data=SimpleNamespace(tags=tags)),
        download_artifacts=lambda *_: tmp_path/'manifest.json',
        get_model_version=lambda *_: SimpleNamespace(version='7', run_id='model'),
        list_artifacts=lambda _: [],
        set_registered_model_alias=lambda *args: changes.append(args),
        set_model_version_tag=lambda *args: changes.append(args),
        search_model_versions=lambda _: [],
    )
    monkeypatch.setitem(sys.modules, 'mlflow', SimpleNamespace(
        set_tracking_uri=lambda _: None, set_experiment=lambda _: None,
        pyfunc=SimpleNamespace(load_model=lambda _: SimpleNamespace(predict=lambda _: restored))))
    monkeypatch.setitem(sys.modules, 'mlflow.models', SimpleNamespace(infer_signature=None))
    monkeypatch.setitem(sys.modules, 'mlflow.tracking', SimpleNamespace(MlflowClient=lambda: client))
    monkeypatch.setitem(sys.modules, 'mlflow.pyfunc', SimpleNamespace(PythonModel=object))
    # Execute the real portable predictor without leaving an import bound to fake MLflow.
    portable_type = runpy.run_module('ml.portable_model')['PortablePumpModel']
    monkeypatch.setitem(sys.modules, 'ml.portable_model', SimpleNamespace(PortablePumpModel=portable_type))
    module = runpy.run_module('ml.register_incremental_model')
    globals_ = module['run'].__globals__
    for name, value in {
        'verify_source_snapshot': lambda *_: None,
        'verify_model_data_link': lambda *_: dict(tags, data_run_id='source', native_report_sha256='source-hash'),
        'load_protocol': lambda _: {'feature_allowlist': fields},
    }.items():
        monkeypatch.setitem(globals_, name, value)

    def file(name, value):
        """Persist small independent JSON inputs and return the path."""
        path = tmp_path/name
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def content_hash(path):
        """Hash each known fixture written to disk."""
        return sha256(path.read_bytes()).hexdigest()

    (tmp_path/'manifest.json').write_bytes(b'remote manifest')
    tags['data_version'] = content_hash(tmp_path/'manifest.json')
    report = file('canonical.json', {'rows': 3_132_184, 'files': [None]*180})
    portable = file('portable.json', {'features': fields, 'mean': [0.]*8, 'std': [1.]*8,
                                     'coefficients': [0.]*8, 'intercept': 0., 'threshold': .7})
    split = file('split.json', {})
    selection = file('selection.json', {'split_descriptor': str(split), 'split_descriptor_sha256': content_hash(split),
                                       'portable_path': str(portable)})
    predictions = tmp_path/'predictions'
    predictions.mkdir()
    pq.write_table(pa.Table.from_pandas(sample), predictions/'part.parquet')
    evaluation = file('evaluation.json', {'selection_descriptor': str(selection), 'selection_sha256': content_hash(selection),
                                         'artifacts': [{'path': str(tmp_path)}], 'fixed_threshold': .7})
    monkeypatch.setitem(globals_, 'verify_descriptor', lambda path, _: json.loads(path.read_bytes()))
    args = SimpleNamespace(output=tmp_path/'receipt.json', source_binding=file('binding.json', {}), source_commit='commit',
                           evaluation=evaluation, canonical_report=report,
                           local_version=file('local.json', {'canonical_report_sha256': content_hash(report)}),
                           remote_version=file('remote.json', {}), protocol=None, tracking_uri='fixture', existing_version='7')
    tags.update({'protocol_sha256': globals_['PROTOCOL_SHA256'], 'evaluation_sha256': content_hash(evaluation),
                 'selection_sha256': content_hash(selection), 'training_data_version': tags['data_version'],
                 'dataset_run_id': 'source', 'source_snapshot_commit': 'commit', 'native_report_sha256': 'source-hash',
                 'deployment_status': 'evaluation_passed_not_production', 'synthetic_data': 'true'})

    if fault:
        with pytest.raises(ValueError, match='Restored registry'):
            module['run'](args)
        assert changes == []
        assert not args.output.exists()
    else:
        module['run'](args)
        assert changes == [('iot-pump-failure-v1', 'candidate', '7'), ('iot-pump-failure-v1', '7', 'latest', 'true')]
        assert json.loads(args.output.read_bytes())['max_abs_probability_difference'] == 0.
