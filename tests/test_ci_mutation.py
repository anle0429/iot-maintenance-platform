"""Exercise mutation selection, inventory accounting and scheduling contracts."""

from importlib import import_module
from pathlib import Path
import json
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def ci():
    """Load the test-only CI entry point lazily."""
    return import_module('scripts.ci-mutation')


def git(cwd, *args):
    """Use real Git revisions instead of manufacturing a list of changed files."""
    return subprocess.check_output(['git', '-C', str(cwd), *args], text=True).strip()


def commit(repo, path, content):
    """Create a commit in the disposable repository used by a selection test."""
    file = repo / path
    file.parent.mkdir(exist_ok=True, parents=True)
    file.write_text(content, encoding='utf-8')
    git(repo, 'add', '--', path)
    git(repo, '-c', 'user.name=CI fixture', '-c', 'user.email=ci@example.invalid', 'commit', '-qm', path)
    return git(repo, 'rev-parse', 'HEAD')


def test_pr_diff_uses_merge_base_and_adds_coupled_campaigns(ci, tmp_path):
    """A base-only documentation commit must not be included in the PR diff."""
    git(tmp_path, 'init', '-q')
    fork = commit(tmp_path, 'README.md', 'fork')
    base = commit(tmp_path, 'tests/test_base_only.py', '# target advanced')
    git(tmp_path, 'checkout', '-q', '--detach', fork)
    head = commit(tmp_path, 'services/feature_api/runtime.py', '# changed on PR')
    plan = ci.plan(tmp_path, 'pr', head, base)
    assert plan['merge_base'] == fork
    assert plan['changed'] == ['services/feature_api/runtime.py']
    assert set(plan['selected']) == {'serving', 'mcp-search', 'drift', 'drift-eventing'}
    assert plan['reason'] == 'mapped source change'


@pytest.mark.parametrize('path', ['tests/mcp/test_tools.py', 'infra/mcp/requirements.txt',
                                   'feature_store/unmapped.py', 'models/example.json'])
def test_uncertain_changes_select_every_campaign(ci, path):
    """A test, config, fixture, or unmapped source change receives a fresh broad run."""
    selected, reason = ci.select([path])
    assert set(selected) == set(ci.PROFILES)
    assert reason == 'unmapped or shared input'


def test_nightly_and_missing_base_cover_the_documented_scope(ci):
    """Nightly and failed PR comparison both request all profiles with no cache."""
    head = git(ROOT, 'rev-parse', 'HEAD')
    nightly = ci.plan(ROOT, 'nightly', head, None)
    fallback = ci.plan(ROOT, 'pr', head, None)
    for status in (nightly, fallback):
        assert set(status['selected']) == set(ci.PROFILES)
        assert status['cache'] == 'disabled'
    assert nightly['mode'] == 'nightly'
    assert fallback['reason'] == 'PR base unavailable or ambiguous'
    assert ci.select(['README.md', 'docs/guide.md'])[0] == []


def test_temporal_pr_mutates_the_changed_file_and_nightly_keeps_all(ci):
    """The incremental temporal target must preserve the declared full nightly inventory."""
    modules = ci.PROFILES['temporal-training'].modules
    pr = {'reason': 'mapped source change', 'changed': ['pipelines/temporal.py']}
    nightly = {'reason': 'fresh full nightly', 'changed': None}
    assert ci.selected_modules('temporal-training', modules, pr) == ['pipelines/temporal.py']
    assert ci.selected_modules('temporal-training', modules, nightly) == modules


def test_strict_gate_keeps_errors_and_pending_in_denominator(ci):
    """A rounded 80 percent, a partial inventory and a strict engine error all fail."""
    assert not ci.score({'killed': 8, 'survived': 2}, strict=False)['passed']
    assert ci.score({'killed': 9, 'timeout': 1}, strict=False)['passed']
    assert not ci.score({'killed': 9, 'timeout': 1}, strict=True)['passed']
    assert not ci.score({'killed': 9, 'pending': 1}, strict=False)['passed']


def test_cosmic_ray_cannot_credit_collection_errors_or_timeouts(ci):
    """Cosmic Ray's nonzero exit is insufficient to establish a failing test."""
    def outcome(output):
        """Build the native result shape of a worker reporting killed."""
        return {'worker_outcome': 'normal', 'test_outcome': 'killed', 'output': output}

    assert ci.cosmic_category(outcome('timeout')) == 'timeout'
    assert ci.cosmic_category(outcome('failed to collect\nIOT_PYTEST_EXIT=2\n')) == 'worker_error'
    assert ci.cosmic_category(outcome('unverified error')) == 'worker_error'
    assert ci.cosmic_category(outcome('1 failed\nIOT_PYTEST_EXIT=1\n')) == 'killed'


def test_mutmut_raw_exit_three_is_not_a_kill(ci, tmp_path):
    """Match the historical observer rule even if the engine labels exit 3 killed."""
    name = 'services.observed.x_sample__mutmut_1'
    metadata = tmp_path / 'services/observed.py.meta'
    metadata.parent.mkdir()
    metadata.write_text(json.dumps({'exit_code_by_key': {name: 3}}))
    records = ci.mutmut_records(tmp_path, ['services/observed.py'])
    assert records == [{'id': name, 'module': 'services/observed.py', 'status': 'worker_error', 'exit': 3}]


def test_jenkins_uses_matching_jobs_with_separate_triggers():
    """Prevent the nightly schedule or automatic PR discovery from moving onto release jobs."""
    seed = (ROOT / 'infra/ci/jenkins-mutation-jobs.groovy').read_text()
    pipeline = (ROOT / 'infra/ci/Mutation.Jenkinsfile').read_text()
    for expression in ('OriginPullRequestDiscoveryTrait', 'ChangeRequestCheckoutStrategy.HEAD',
                       "PeriodicFolderTrigger('15m')", "BranchSpec('*/main')", "TZ=Etc/UTC\\n15 8 * * *"):
        assert expression in seed
    assert 'checkout scm' in pipeline and 'CHANGE_TARGET' in pipeline and 'git fetch --no-tags origin' in pipeline
    assert 'node(\'iot-mutation\')' in pipeline and 'disableConcurrentBuilds()' in pipeline
    assert pipeline.index('finally {') < pipeline.index('archiveArtifacts') < pipeline.index('deleteDir()')


def test_agent_security_restores_archived_fixtures_before_baseline(ci, tmp_path, monkeypatch):
    """Restore the archived answer fixture in the disposable checkout before testing."""
    from sys import executable

    work = tmp_path / 'work'
    work.mkdir()
    (work / 'answer.py').write_text('answer = 1\n')
    fixture = work / 'restored-fixture.json'

    def fake_run(command, cwd, env, output, log, timeout, commands):
        """Mark restoration while preserving the expected engine version check."""
        if log == 'engine.txt':
            (output / log).write_text(ci.COSMIC_VERSION)
        if log == 'evidence-restore.txt':
            assert command[-1] == 'scripts/unpack-evidence.py' and cwd == work
            fixture.write_text('{}')
        return 0

    def baseline_with_fixture(run, tests, output):
        """Require the fixture to exist before the baseline starts."""
        assert fixture.is_file()
        raise ValueError('test baseline reached')

    monkeypatch.setattr(ci, 'run_command', fake_run)
    monkeypatch.setattr(ci, 'baseline', baseline_with_fixture)
    report = ci.run_profile(ci.PROFILES['agent-security'], ['answer.py'], ['tests'], tmp_path / 'report', work,
                            Path(executable))
    assert report['error'] == 'test baseline reached'
