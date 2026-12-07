"""Plan PR mutation campaigns and run their native engines in fresh Git snapshots."""

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic
import tomllib
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parents[1]
COSMIC_VERSION = '8.7.0'
GO_ENGINE = 'github.com/avito-tech/go-mutesting v0.0.0-20261002081621-9ce5f731e321'
PYTEST_EXIT = 'IOT_PYTEST_EXIT='
TOOL_INPUTS = (
    'infra/ci/install-mutation-tools.sh', 'infra/ci/requirements-serving-tests.lock',
    'infra/observability/requirements.lock', 'infra/llm-observability/requirements-http.lock',
    'infra/llm-observability/requirements-tests.lock', 'infra/mcp/requirements.txt',
    'infra/mcp/requirements-tests.txt', 'infra/mcp/requirements-cosmic-ray.txt',
)


@dataclass(frozen=True)
class Profile:
    """Declare one independent score and its native tests."""

    environment: str
    config: str | None = None
    modules: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    timeout: int = 3600
    restore_evidence: bool = False


PROFILES = {
    'temporal-training': Profile('cosmic', modules=(
        'pipelines/temporal.py', 'feature_store/training_samples.py', 'ml/training_contract.py', 'ml/evaluation.py',
    ), tests=(
        'tests/test_temporal.py', 'tests/test_training_samples.py', 'tests/test_training_contract.py',
    )),
    'serving': Profile('api', 'pyproject.toml'),
    'drift': Profile('api', 'infra/drift-api/mutation.toml'),
    'drift-eventing': Profile('api', 'infra/eventing/mutmut.toml'),
    'api-observability': Profile('api', 'infra/observability/mutmut.toml'),
    'llm-observer': Profile('observer', 'infra/llm-observability/mutmut.toml', timeout=7200),
    'mcp-search': Profile('cosmic', modules=(
        'services/mcp_tools/app.py', 'services/mcp_tools/auth.py', 'services/mcp_tools/contracts.py',
        'services/mcp_tools/runtime.py', 'services/rag_search/app.py', 'services/rag_search/contracts.py',
        'services/rag_search/reader.py',
    ), tests=('tests/mcp',), timeout=10800),
    'agent-security': Profile('cosmic', modules=('agents/admission.py', 'agents/answer_acceptance.py'), tests=(
        'tests/test_agent_admission.py', 'tests/test_agent_admission_ci.py', 'tests/test_agent_answer_acceptance.py',
        'tests/test_admission_cli_observed.py',
    ), restore_evidence=True),
    'model-control': Profile('go', modules=('tools/model-control/main.go',), tests=('go test -count=1 -json .',)),
}

# Route known source boundaries and direct consumers together. Other inputs take the broad path.
DEPENDENCIES = {
    'pipelines/temporal.py': ('temporal-training',),
    'ml/evaluation.py': ('temporal-training',),
    'feature_store/training_samples.py': ('temporal-training',),
    'ml/training_contract.py': ('temporal-training', 'serving', 'mcp-search'),
    'services/feature_api/': ('serving', 'mcp-search', 'drift', 'drift-eventing'),
    'services/predictor/': ('serving', 'drift', 'drift-eventing', 'mcp-search'),
    'services/ab_api/': ('serving',),
    'services/drift_api/': ('drift', 'drift-eventing', 'mcp-search'),
    'services/observed.py': ('api-observability', 'serving', 'drift', 'drift-eventing', 'mcp-search'),
    'llm_observability/': ('llm-observer',),
    'services/mcp_tools/': ('mcp-search',),
    'services/rag_search/': ('mcp-search',),
    'agents/admission.py': ('agent-security',),
    'agents/answer_acceptance.py': ('agent-security',),
    'tools/model-control/main.go': ('model-control',),
}


def git(root, *args):
    """Read committed Git inputs without accepting replacement objects."""
    return subprocess.check_output(['git', '--no-replace-objects', '-C', str(root), *args])


def tool_inputs(root, revision):
    """Bind the read-only agent provisioning inputs to the exact checked-out test revision."""
    return {name: sha256(git(root, 'show', revision + ':' + name)).hexdigest() for name in TOOL_INPUTS}


def select(paths):
    """Select whole campaigns and use full scope for any unmapped executable input."""
    groups = set()
    for name in paths:
        mapped = next((items for key, items in DEPENDENCIES.items()
                       if name == key or (key.endswith('/') and name.startswith(key))), None)
        if mapped:
            groups.update(mapped)
        elif name == 'README.md' or (name.startswith('docs/') and name.endswith('.md')
                                     and not name.startswith(('docs/evidence/', 'docs/evidence-archive/'))):
            continue
        else:
            return list(PROFILES), 'unmapped or shared input'
    return [name for name in PROFILES if name in groups], 'mapped source change' if groups else 'documentation only'


def plan(root, mode, head, base):
    """Compare the PR head to the one common ancestor of its target and branch."""
    record = {'mode': mode, 'head': head, 'base': base, 'merge_base': None, 'changed': None, 'cache': 'disabled'}
    reason = 'fresh full nightly' if mode == 'nightly' else 'PR base unavailable or ambiguous'
    groups = list(PROFILES)
    if mode == 'pr' and base:
        try:
            ancestors = git(root, 'merge-base', '--all', head, base).decode().splitlines()
            if len(ancestors) == 1 and git(root, 'rev-parse', '--is-shallow-repository').strip() == b'false':
                # No rename collapsing. Both paths matter for moves or deletions.
                raw = git(root, 'diff', '--name-only', '--no-renames', '-z', ancestors[0], head, '--')
                paths = raw.decode('utf-8').rstrip('\0').split('\0') if raw else []
                groups, reason = select(paths)
                record.update(merge_base=ancestors[0], changed=paths)
        except (subprocess.CalledProcessError, UnicodeError):
            pass
    return {**record, 'reason': reason, 'selected': groups, 'excluded_campaigns': sorted(PROFILES.keys() - set(groups))}


def profile_inputs(profile, tracked, read_config):
    """Reuse the existing mutmut selections and expand the original all-package drift profile."""
    if not profile.config:
        return list(profile.modules), list(profile.tests)
    config = tomllib.loads(read_config(profile.config).decode())['tool']['mutmut']
    modules = config.get('only_mutate') or [name for name in tracked if name.endswith('.py')
        and any(name.startswith(prefix) for prefix in config['source_paths'])]
    return sorted(modules), config['pytest_add_cli_args_test_selection']


def selected_modules(name, modules, selection):
    """Mutate changed temporal/training files with the full original campaign baseline."""
    if name != 'temporal-training' or selection['reason'] != 'mapped source change':
        return modules
    return [module for module in modules if module in selection['changed']] or modules


def score(counts, *, strict):
    """Score exact killed/total; strict mutmut profiles also require normal completion of every test."""
    total = sum(counts.values())
    killed = counts.get('killed', 0)
    complete = total > 0 and not (counts.get('pending', 0) or counts.get('skipped', 0))
    normal = killed + counts.get('survived', 0) == total
    return {'total': total, 'counts': dict(counts), 'complete_inventory': complete,
            'strict_score_percent': 100 * killed / total if total else None,
            'threshold_percent_exclusive': 80, 'passed': complete and (normal or not strict) and killed * 5 > total * 4}


def cosmic_category(result):
    """Reuse native classifications, requiring an actual pytest failure before giving kill credit."""
    category = import_module('scripts.summarize-mcp-mutations').category(result)
    if category in {'killed', 'survived'}:
        expected = '1' if category == 'killed' else '0'
        if re.findall(r'^' + PYTEST_EXIT + r'(\d+)\s*$', result.get('output', ''), re.M) != [expected]:
            return 'worker_error'
    return category


def cosmic_ledger(path, modules):
    """Read one native descriptor per unique job, including pending work."""
    jobs = {}
    descriptors = set()
    for line in path.read_text(encoding='utf-8').splitlines():
        work, result = json.loads(line)
        mutant, = work['mutations']
        module = mutant['module_path'].replace('\\', '/')
        descriptor = json.dumps(mutant, sort_keys=True)
        identifier = work['job_id']
        if identifier in jobs or descriptor in descriptors or module not in modules:
            raise ValueError('Unexpected or duplicate Cosmic Ray work')
        descriptors.add(descriptor)
        jobs[identifier] = (work, result, module)
    if {module for _, _, module in jobs.values()} != set(modules):
        raise ValueError('Cosmic Ray generated no work for one or more declared modules')
    return jobs


def mutmut_records(folder, modules):
    """Reconcile the complete per-file native state using raw pytest exit codes."""
    codes = {0: 'survived', 1: 'killed', None: 'pending', 5: 'no_test', 33: 'no_test',
             34: 'skipped', 36: 'timeout', 24: 'timeout', -24: 'timeout', 152: 'timeout', 255: 'timeout'}
    records = []
    seen = set()
    for path in sorted(folder.rglob('*.py.meta')):
        module = path.relative_to(folder).as_posix().removesuffix('.meta')
        metadata = json.loads(path.read_bytes())
        for identity, code in metadata['exit_code_by_key'].items():
            if module not in modules or identity in seen:
                raise ValueError('Unexpected or duplicate mutmut work')
            seen.add(identity)
            typed = identity in metadata.get('type_check_error_by_key', {})
            records.append({'id': identity, 'module': module, 'status': 'worker_error' if typed else codes.get(code, 'worker_error'),
                            'exit': code})
    return records


def save(path, value):
    """Write portable CI report JSON."""
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n', encoding='utf-8')


def worker_environment(work, python):
    """Pass the OS essentials and the test interpreter, without inherited lab settings or tokens."""
    env = {key: os.environ[key] for key in ('PATH', 'SYSTEMROOT', 'WINDIR', 'COMSPEC') if key in os.environ}
    home = work / '.ci-home'
    tmp = home / 'tmp'
    tmp.mkdir(parents=True)
    return {**env, 'PATH': str(python.parent) + os.pathsep + env.get('PATH', ''), 'HOME': str(home), 'USERPROFILE': str(home),
            'TMPDIR': str(tmp), 'TMP': str(tmp), 'TEMP': str(tmp),
            'PYTHONPATH': str(work), 'PYTHONUTF8': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONUNBUFFERED': '1',
            'NO_COLOR': '1', 'HYPOTHESIS_STORAGE_DIRECTORY': str(home / 'hypothesis')}


def run_command(command, work, env, output, log, timeout, commands):
    """Retain console, arguments, exit and wall time for successful and unsuccessful processes."""
    started = monotonic()
    entry = {'argv': list(map(str, command)), 'log': log, 'timeout_seconds': timeout, 'exit': None}
    commands.append(entry)
    try:
        with (output / log).open('xb') as stream:
            with subprocess.Popen(entry['argv'], cwd=work, env=env, stdout=stream, stderr=subprocess.STDOUT,
                                  start_new_session=os.name == 'posix') as process:
                try:
                    entry['exit'] = process.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    if os.name == 'posix':
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                    else:
                        process.kill()
                    process.wait()
                    raise
        return entry['exit']
    finally:
        entry['seconds'] = round(monotonic() - started, 3)
        save(output / 'commands.json', commands)


def baseline(run, tests, output):
    """Run the original selected test suite and reject skipped or empty baselines."""
    junit = output / 'baseline.xml'
    if run(['pytest', '-q', '-p', 'no:cacheprovider', *tests, '--junitxml=' + str(junit)], 'baseline.txt', 300):
        raise ValueError('Original test suite failed')
    cases = list(ElementTree.parse(junit).iter('testcase'))
    if not cases or any(case.find(kind) is not None for case in cases for kind in ('failure', 'error', 'skipped')):
        raise ValueError('Original test suite has empty, failed or skipped coverage')
    return len(cases)


def run_cosmic(run, python, tests, modules, output, timeout):
    """Start a fresh native ledger and reconcile every generated job after execution."""
    command = shlex.join([python.as_posix(), '-B', 'scripts/ci-mutation.py', 'pytest-worker', *tests])
    config = output / 'profile.toml'
    config.write_text('[cosmic-ray]\nmodule-path = ' + json.dumps(modules) + '\nexcluded-modules = []\ntimeout = 60.0\n'
                      + 'test-command = ' + json.dumps(command) + '\n[cosmic-ray.distributor]\nname = "local"\n', encoding='utf-8')
    initial = output / 'inventory.jsonl'
    final = output / 'results.jsonl'
    session = output / 'session.sqlite'
    cli = 'cosmic_ray.cli'
    if (run([cli, 'init', config, session], 'init.txt', 180)
            or run([cli, 'dump', session], initial.name, 120)):
        raise ValueError('Cosmic Ray inventory initialization failed')
    expected = cosmic_ledger(initial, modules)
    if any(result is not None for _, result, _ in expected.values()):
        raise ValueError('Expected a fresh Cosmic Ray ledger')
    try:
        failed = run([cli, 'exec', config, session], 'mutation.txt', timeout) != 0
    except subprocess.TimeoutExpired:
        failed = True
    if run([cli, 'dump', session], final.name, 120):
        raise ValueError('Cosmic Ray ledger export failed')
    actual = cosmic_ledger(final, modules)
    if {key: value[0] for key, value in expected.items()} != {key: value[0] for key, value in actual.items()}:
        raise ValueError('Cosmic Ray results differ from the original inventory')
    return [{'id': identifier, 'module': module, 'status': cosmic_category(result), 'mutation': work['mutations'][0]}
            for identifier, (work, result, module) in actual.items()], failed


def run_mutmut(run, work, modules, output, timeout):
    """Keep mutmut's reports and the raw ledgers needed to authenticate native outcomes."""
    try:
        failed = run(['mutmut', 'run', '--max-children', '2'], 'mutation.txt', timeout) != 0
    except subprocess.TimeoutExpired:
        failed = True
    raw = work / 'mutants'
    retained = output / 'mutmut-native'
    for path in raw.rglob('*.py.meta'):
        target = retained / path.relative_to(raw)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)
        if path.with_suffix('').is_file():
            shutil.copyfile(path.with_suffix(''), target.with_suffix(''))
    records = mutmut_records(retained, modules)
    if not failed:
        failed = bool(run(['mutmut', 'results', '--all', 'true'], 'mutmut-all-results.txt', 90))
        failed |= bool(run(['mutmut', 'export-cicd-stats'], 'mutmut-export.txt', 90))
        native = raw / 'mutmut-cicd-stats.json'
        if native.exists():
            stats = json.loads(native.read_bytes())
            shutil.copyfile(native, output / native.name)
            failed |= stats['total'] != len(records)
        else:
            failed = True
    return records, failed


def run_go(work, env, output, timeout, commands, source_sha):
    """Use the recorded go-mutesting harness and retain every native test stream."""
    workdir = work / 'tools/model-control'
    go = shutil.which('go', path=env['PATH'])
    tool = shutil.which('go-mutesting', path=env['PATH'])
    if not go or not tool or os.name != 'posix':
        raise ValueError('The Go campaign requires the provisioned Linux Go and go-mutesting tools')
    raw = workdir / 'mutation-records'
    env.update(GOTELEMETRY='off', GOTOOLCHAIN='local', GOPROXY='off', GOFLAGS='-p=2', GOMAXPROCS='2', CGO_ENABLED='0',
               GOCACHE=str(work / '.ci-home/go-cache'), IOT_GO=go, IOT_MUTATION_WORKDIR=str(workdir),
               IOT_MUTATION_RESULTS=str(raw), IOT_MUTATION_SOURCE_SHA256=source_sha, IOT_MUTATION_MIN_TESTS='14')

    def call(args, log, limit):
        """Record each Go process without using a shell."""
        return run_command(args, workdir, env, output, log, limit, commands)

    if (call([go, 'version', '-m', tool], 'engine.txt', 30)
            or ('mod', *GO_ENGINE.split()) not in {tuple(line.split()[:3]) for line in (output / 'engine.txt').read_text().splitlines()}):
        raise ValueError('go-mutesting does not match the recorded engine pin')
    coverage = output / 'coverage.out'
    if call([go, 'test', '-count=1', '-json', '-coverprofile=' + str(coverage), '.'], 'baseline.txt', 300):
        raise ValueError('Original Go test suite failed')
    events = [json.loads(line) for line in (output / 'baseline.txt').read_bytes().splitlines()]
    cases = {event['Test'] for event in events if event.get('Action') == 'pass' and event.get('Test')}
    if len(cases) < 14 or any(event.get('Action') == 'skip' for event in events):
        raise ValueError('Original Go test suite must run all adapter cases')
    blocks = [row.rsplit(' ', 2) for row in coverage.read_text().splitlines()[1:]]
    statements = sum(int(block[1]) for block in blocks)
    covered = sum(int(block[1]) for block in blocks if int(block[2]) > 0)
    if not statements or covered * 10 <= statements * 9:
        raise ValueError('Original Go statement coverage must exceed 90%')
    config = output / 'mutation.yaml'
    config.write_text('skip_without_test: false\nskip_with_build_tags: false\njson_output: true\nhtml_output: true\nsilent_mode: false\n')
    helper = work / 'scripts/go-mutation-exec.py'
    helper.chmod(0o755)
    try:
        failed = call([tool, '--config=' + str(config), '--exec=' + str(helper), '--exec-timeout=12',
                       'main.go'], 'mutation.txt', timeout) != 0
    except subprocess.TimeoutExpired:
        failed = True
    if raw.exists():
        shutil.copytree(raw, output / raw.name)
    for name in ('report.json', 'go-mutesting-report.html'):
        if (workdir / name).is_file():
            shutil.copyfile(workdir / name, output / ('native-' + name))
    native = json.loads((output / 'native-report.json').read_bytes())
    rows = [json.loads(line) for line in (raw / 'records.jsonl').read_bytes().splitlines()]
    labels = {'killed_by_failing_test': 'killed', 'survived': 'survived', 'test_timeout': 'timeout'}
    records = [{'id': row['mutant_sha256'], 'module': 'tools/model-control/main.go',
                'status': labels.get(row['reason'], 'worker_error'), 'exit': row['native_test_exit']} for row in rows]
    actual = {entry['id']: entry['status'] for entry in records}
    failed |= len(actual) != len(records) or native['stats']['totalMutantsCount'] != len(records)
    for key, status in [('killed', 'killed'), ('escaped', 'survived')]:
        expected = {sha256(item['mutator']['mutatedSourceCode'].encode()).hexdigest() for item in native.get(key) or []}
        failed |= expected != {digest for digest, observed in actual.items() if observed == status}
    return records, failed, len(cases), 100 * covered / statements


def run_profile(profile, modules, tests, output, work, python):
    """Run the baseline and a fresh engine session for one campaign."""
    output.mkdir()
    commands = []
    started = monotonic()
    engine = 'go-mutesting' if profile.environment == 'go' else ('mutmut' if profile.config else 'cosmic-ray')
    report = {'modules': modules, 'tests': tests, 'engine': engine, 'passed': False}
    try:
        sources = {name: sha256((work / name).read_bytes()).hexdigest() for name in modules}
        env = worker_environment(work, python)

        def run(args, log, timeout):
            """Use the same explicit interpreter and environment throughout the campaign."""
            return run_command([python, '-B', '-m', *args], work, env, output, log, timeout, commands)

        report['source_sha256'] = sources
        if engine != 'go-mutesting':
            version_script = 'from importlib.metadata import version; print(version(' + repr(engine) + '))'
            if (run_command([python, '-VV'], work, env, output, 'python.txt', 30, commands)
                    or run_command([python, '-c', version_script], work, env, output, 'engine.txt', 30, commands)
                    or run(['pip', 'freeze', '--all'], 'requirements-installed.txt', 60)):
                raise ValueError('Test runtime or dependency inventory unavailable')
            installed = (output / 'engine.txt').read_text().strip()
            expected = {'api': '3.8.0', 'observer': '3.8.1', 'cosmic': COSMIC_VERSION}
            if installed != expected[profile.environment]:
                raise ValueError(f'Unexpected {engine} version: {installed}')
            report['engine_version'] = installed
            if profile.restore_evidence and run_command([python, '-B', '-S', 'scripts/unpack-evidence.py'], work, env,
                                                        output, 'evidence-restore.txt', 180, commands):
                raise ValueError('Archived baseline fixtures could not be restored')
            report['baseline_tests'] = baseline(run, tests, output)
        if profile.config:
            config = (work / profile.config).read_bytes()
            (output / 'profile.toml').write_bytes(config)
            (work / 'pyproject.toml').write_bytes(config)
            records, failed = run_mutmut(run, work, modules, output, profile.timeout)
        elif engine == 'cosmic-ray':
            records, failed = run_cosmic(run, python, tests, modules, output, profile.timeout)
        else:
            records, failed, count, coverage = run_go(work, env, output, profile.timeout, commands, sources[modules[0]])
            report.update(baseline_tests=count, statement_coverage_percent=coverage, engine_version=GO_ENGINE)
        save(output / 'mutants.json', records)
        save(output / 'survivors.json', [entry for entry in records if entry['status'] == 'survived'])
        report.update(score(Counter(entry['status'] for entry in records), strict=bool(profile.config)))
        report['modules_without_mutants'] = sorted(set(modules) - {entry['module'] for entry in records})
        if failed or report['modules_without_mutants']:
            report.update(passed=False, error='Native run failed or one or more declared modules generated no mutants')
        if any(sha256((work / name).read_bytes()).hexdigest() != digest for name, digest in sources.items()):
            report.update(passed=False, error='Disposable source was not restored to its original digest')
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, ElementTree.ParseError) as error:
        report.update(passed=False, error=str(error))
    finally:
        report['seconds'] = round(monotonic() - started, 3)
        save(output / 'report.json', report)
    return report


def execute(root, output, mode, head, base, python_dir, plan_only):
    """Use a clean archive per campaign and never consume a stored mutation result."""
    started = monotonic()
    output.mkdir(parents=True, exist_ok=False)
    report = {**plan(root, mode, head, base), 'started_utc': datetime.now(timezone.utc).isoformat(),
              'tree': git(root, 'rev-parse', head + '^{tree}').decode().strip(), 'plan_only': plan_only, 'passed': False}
    save(output / 'selection.json', report)
    tracked = git(root, 'ls-tree', '-rz', '--name-only', head).decode().strip('\0').split('\0')
    definitions = {name: profile_inputs(profile, tracked, lambda path: git(root, 'show', head + ':' + path))
                   for name, profile in PROFILES.items()}
    modules_by_campaign = {name: selected_modules(name, definitions[name][0], report) for name in report['selected']}
    report['tested_scope'] = sorted({module for modules in modules_by_campaign.values() for module in modules})
    report['excluded_scope'] = sorted({module for modules, _ in definitions.values() for module in modules}
                                      - set(report['tested_scope']))
    report['out_of_scope_changes'] = sorted(set(report['changed'] or []) - set(report['tested_scope']))
    report['campaigns'] = {}
    save(output / 'selection.json', report)
    if plan_only:
        return {**report, 'passed': None}
    if report['selected']:
        if python_dir is not None:
            pins = python_dir / 'inputs.json'
            current = tool_inputs(root, head)
            report['tool_inputs_sha256'] = current
            if not pins.is_file() or json.loads(pins.read_bytes()) != current:
                report['error'] = 'Test-agent dependencies are not provisioned for this revision; refresh the isolated agent'
                save(output / 'report.json', report)
                return report
        with TemporaryDirectory(prefix='iot-mutation-') as directory:
            scratch = Path(directory)
            archive = scratch / 'source.tar'
            subprocess.run(['git', '--no-replace-objects', '-C', str(root), 'archive', '--format=tar',
                            '-o', str(archive), head], check=True, timeout=120)
            for name in report['selected']:
                profile = PROFILES[name]
                with TemporaryDirectory(prefix=name + '-', dir=scratch) as folder:
                    work = Path(folder)
                    with tarfile.open(archive) as source:
                        source.extractall(work, filter='data')
                    environment = 'api' if profile.environment == 'go' else profile.environment
                    python = (python_dir / environment / 'bin/python') if python_dir else Path(sys.executable)
                    report['campaigns'][name] = run_profile(profile, modules_by_campaign[name], definitions[name][1],
                                                            output / name, work, python)
                save(output / 'report.json', report)
    report.update(passed=all(item['passed'] for item in report['campaigns'].values()), seconds=round(monotonic() - started, 3))
    save(output / 'report.json', report)
    return report


def main():
    """Plan or run a pinned PR/head checkout, or expose pytest's raw worker exit to Cosmic Ray."""
    if sys.argv[1:2] == ['pytest-worker']:
        args = [sys.executable, '-B', '-m', 'pytest', '-xq', '-p', 'no:cacheprovider', *sys.argv[2:]]
        # Combine stderr with stdout so Cosmic Ray retains collection and harness failures too.
        result = subprocess.run(args, stderr=subprocess.STDOUT, check=False)
        print(PYTEST_EXIT + str(result.returncode), flush=True)
        return result.returncode
    sys.path.insert(0, str(ROOT))
    if sys.argv[1:] == ['tool-inputs']:
        print(json.dumps(tool_inputs(ROOT, 'HEAD'), indent=2))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mode', choices=['pr', 'nightly'], required=True)
    parser.add_argument('--base', help='Full SHA of the actual PR target tip at checkout')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--python-dir', type=Path, help='Directory holding api, observer and cosmic Linux venvs')
    parser.add_argument('--plan-only', action='store_true')
    args = parser.parse_args()
    if args.base and not re.fullmatch('[0-9a-f]{40}', args.base):
        parser.error('--base must be a full Git SHA')
    head = git(ROOT, 'rev-parse', 'HEAD').decode().strip()
    report = execute(ROOT, args.output.resolve(), args.mode, head, args.base,
                     args.python_dir.resolve() if args.python_dir else None, args.plan_only)
    print(json.dumps(report, indent=2))
    return int(report['passed'] is False)


if __name__ == '__main__':
    raise SystemExit(main())
