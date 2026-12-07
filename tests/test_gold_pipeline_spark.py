"""Exercise DP2 and DP3 validation with small controlled Spark fixtures."""

from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


@unittest.skipUnless(importlib.util.find_spec('pyspark') or os.getenv('IOT_REQUIRE_SPARK'), 'requires the Spark runtime')
class GoldPipelineTests(unittest.TestCase):
    """Check equal-count corruption, joins, measures and temporal boundaries."""

    @classmethod
    def setUpClass(cls):
        """Start the same Spark engine used by the data-pipeline container."""
        from pyspark.sql import SparkSession

        cls.spark = (SparkSession.builder.master('local[2]').appName('Gold pipeline regression')
                     .config('spark.sql.session.timeZone', 'UTC').config('spark.sql.shuffle.partitions', '2')
                     .config('spark.ui.enabled', 'false').getOrCreate())
        cls.spark.sparkContext.setLogLevel('ERROR')
        cls.addClassCleanup(cls.spark.stop)
        cls.at = datetime(2026, 10, 1, 1, tzinfo=timezone.utc)
        cls.config = SimpleNamespace(start=cls.at, end=cls.at + timedelta(hours=4),
                                     unique_rows=10, sample_seconds=60, machine_count=1)

    def frame(self, rows, schema):
        """Create typed fixture rows so nulls and timestamps use normal Spark semantics."""
        return self.spark.createDataFrame(rows, schema)

    def warehouse(self):
        """Set up one machine with a factory change and independent fact grains."""
        from pyspark.sql import functions as F
        from pipelines.chunk_ingest import PAYLOAD
        from pipelines.transforms import build_dim_machine, temporal_fact

        before = self.at - timedelta(minutes=5)
        raw = self.frame([('r1', before), ('r2', self.at)], 'event_id string, event_ts timestamp')
        raw = (raw.withColumn('machine_id', F.lit('P')).withColumn('created_ts', F.col('event_ts'))
               .withColumn('source_path', F.lit('fixture.jsonl')).withColumn('current_a', F.lit(5.0)))
        for column in PAYLOAD:
            if column not in raw.columns:
                raw = raw.withColumn(column, F.lit(None).cast('string'))
        machines = self.frame([('P', 'old', before, before), ('P', 'new', self.at, self.at)],
                              'machine_id string, factory_id string, valid_from_ts timestamp, recorded_ts timestamp')
        failures = self.frame([('f1', 'P', self.at), ('f2', 'P', self.at)],
                              'failure_id string, machine_id string, failure_start_ts timestamp')
        maintenance = self.frame([('m1', 'P', self.at, 7)],
                                 'maintenance_id string, machine_id string, start_ts timestamp, duration_minutes int')
        dimension = build_dim_machine(machines, self.config.start.isoformat()).cache()
        self.addCleanup(dimension.unpersist)
        bronze = {'bronze/raw_telemetry': raw, 'bronze/raw_machines': machines,
                  'bronze/raw_failures': failures, 'bronze/raw_maintenance': maintenance}
        dp2 = {'silver/stg_telemetry': raw, 'silver/stg_failures': failures, 'silver/stg_maintenance': maintenance,
               'gold/dim_machine': dimension, 'gold/dim_factory': dimension.select('factory_id').distinct(),
               'gold/fact_telemetry': temporal_fact(raw, dimension, 'event_ts'),
               'gold/fact_failure': temporal_fact(failures, dimension, 'failure_start_ts'),
               'gold/fact_maintenance': temporal_fact(maintenance, dimension, 'start_ts')}
        return bronze, dp2

    def validate(self, stage, upstream, outputs, config=None):
        """Call the publication validator with Spark frames and a simulated matching manifest."""
        from pipelines import orchestrated_job as job
        from pipelines.orchestration_contract import stage_path

        source = SimpleNamespace(config=config or self.config, unchanged=lambda: None, manifest_sha256='fixture')
        manifest = {'tables': {name: {'rows': frame.count(), 'schema': frame.schema.jsonValue()}
                               for name, frame in outputs.items()}, 'known_answer_checks': {'fixture': True}}
        with TemporaryDirectory() as directory:
            root = Path(directory)
            current = stage_path(root, 'fixture-gold', stage)
            current.mkdir(parents=True)
            (current / '_INGESTED.json').write_text('{}', encoding='utf-8')
            with (patch.object(job, 'ChunkSource', return_value=source),
                  patch.object(job, 'verified_manifest', return_value=manifest),
                  patch.object(job, 'load', side_effect=lambda spark, path, name: (outputs if path == current else upstream)[name])):
                result = job.validate(self.spark, root, 'fixture-gold', stage)
            self.assertEqual(result['passed'], all(row['passed'] for row in result['checks']))
            return result

    def test_warehouse_rejects_wrong_versions_duplicate_events_and_inflated_measures(self):
        """Catch corrupt facts whose row count and non-null machine keys still look valid."""
        from pyspark.sql import functions as F

        upstream, valid = self.warehouse()
        config = SimpleNamespace(**{**vars(self.config), 'unique_rows': 2})
        on_time = valid['gold/fact_telemetry'].orderBy('event_ts').collect()
        self.assertEqual([(r.event_id, r.factory_id) for r in on_time], [('r1', 'old'), ('r2', 'new')])
        self.assertEqual(sum(r.current_a for r in on_time), 10)
        self.assertTrue(self.validate('dp2', upstream, valid, config)['passed'])
        first = valid['gold/fact_telemetry'].filter("event_id = 'r1'")
        # Equal-count duplication, a non-null invalid foreign key and an inflated measure.
        damaged = {**valid, 'gold/fact_telemetry': first.unionByName(first),
                   'gold/fact_failure': valid['gold/fact_failure'].withColumn('machine_sk', F.lit('unknown')),
                   'gold/fact_maintenance': valid['gold/fact_maintenance'].withColumn('duration_minutes', F.lit(14))}
        result = self.validate('dp2', upstream, damaged, config)
        self.assertFalse(result['passed'])
        self.assertEqual({row['table'] for row in result['checks'] if not row['passed']},
                         {'gold/fact_telemetry', 'gold/fact_failure', 'gold/fact_maintenance'})

    def test_features_and_labels_reject_equal_count_wrong_keys_and_future_clocks(self):
        """Reject duplicated or null snapshot keys and feature/label times beyond their contracts."""
        from pyspark.sql import functions as F
        from pipelines.features import compute_features, label_snapshots

        minutes = [self.at + timedelta(minutes=i) for i in range(10)]
        readings = self.frame([(f'r{i}', 'P', at, at, 10.0, 'operating') for i, at in enumerate(minutes)],
                              'event_id string, machine_id string, event_ts timestamp, received_ts timestamp, '
                              'temperature_c double, operating_status string')
        for name in ('vibration_rms_mm_s', 'current_a', 'rpm'):
            readings = readings.withColumn(name, readings.temperature_c)
        failures = self.frame([], 'failure_id string, machine_id string, failure_start_ts timestamp, recorded_ts timestamp')
        maintenance = self.frame([], 'maintenance_id string, machine_id string, start_ts timestamp')
        machines = self.frame([('P', self.at - timedelta(days=30), self.at)],
                              'machine_id string, installed_at timestamp, valid_from_ts timestamp')
        snapshots = readings.filter(F.minute('event_ts') % 5 == 0).select(
            'machine_id', F.col('event_ts').alias('event_timestamp'), 'operating_status')
        features = compute_features(snapshots, readings, machines, failures).localCheckpoint(eager=True)
        labels = label_snapshots(snapshots, failures, maintenance, self.config.end.isoformat()).localCheckpoint(eager=True)
        upstream = {'silver/stg_telemetry': readings}
        valid = {'features/feat_machine_10m': features, 'features/label_failure_1h': labels}
        self.assertTrue(self.validate('dp3', upstream, valid)['passed'])
        first = labels.filter(F.col('event_timestamp') == self.at)
        result = self.validate('dp3', upstream, {**valid, 'features/label_failure_1h': first.unionByName(first)})
        self.assertFalse(result['passed'], 'duplicate label replaced another snapshot without changing the count')
        broken_features = features.withColumn('max_received_ts', F.expr('event_timestamp + INTERVAL 1 SECOND'))
        broken_labels = labels.withColumn('machine_id', F.lit(None).cast('string')).withColumn('label_available_ts', F.col('event_timestamp'))
        result = self.validate('dp3', upstream, {'features/feat_machine_10m': broken_features, 'features/label_failure_1h': broken_labels})
        self.assertFalse(result['passed'])
        self.assertFalse(next(row['passed'] for row in result['checks'] if row['name'] == 'event_and_arrival_availability'))
        rejected = {row['name'] for row in result['checks'] if not row['passed'] and row['table'] == 'features/label_failure_1h'}
        self.assertTrue({'machine_time_grain', 'label_availability_clocks'} <= rejected)

    def test_dp3_ingest_keeps_snapshots_before_factory_change(self):
        """Installation age comes from the initial version, even when the factory has changed."""
        from pyspark.sql import functions as F
        from pipelines import orchestrated_job as job
        from pipelines.orchestration_contract import stage_path

        later = self.at + timedelta(minutes=5)
        installed = self.at - timedelta(days=30)
        readings = self.frame([('r1', 'P', self.at, self.at, 10.0, 'operating'),
                               ('r2', 'P', later, later, 20.0, 'operating')],
                              'event_id string, machine_id string, event_ts timestamp, received_ts timestamp, '
                              'temperature_c double, operating_status string')
        for name in ('vibration_rms_mm_s', 'current_a', 'rpm'):
            readings = readings.withColumn(name, readings.temperature_c)
        upstream = {
            'silver/stg_telemetry': readings,
            'silver/stg_failures': self.frame([], 'failure_id string, machine_id string, failure_start_ts timestamp, recorded_ts timestamp'),
            'silver/stg_maintenance': self.frame([], 'maintenance_id string, machine_id string, start_ts timestamp'),
            'gold/dim_machine': self.frame([('P', installed, self.at, False), ('P', installed, later, True)],
                                          'machine_id string, installed_at timestamp, valid_from_ts timestamp, is_current boolean'),
        }
        source = SimpleNamespace(config=SimpleNamespace(start=self.at, end=self.config.end, to_dict=lambda: {}),
                                 unchanged=lambda: None, manifest_sha256='fixture', receipt_sha256='fixture')
        with TemporaryDirectory() as directory:
            root = Path(directory)
            previous = stage_path(root, 'fixture-gold', 'dp2')
            load = job.load
            with (patch.object(job, 'ChunkSource', return_value=source),
                  patch.object(job, 'verified_manifest', return_value={'source_manifest_sha256': 'fixture'}),
                  patch.object(job, 'digest', return_value='fixture'),
                  patch.object(job, 'run_spark_checks', return_value={'fixture': True}),
                  patch.object(job, 'load', side_effect=lambda spark, path, name:
                               upstream[name] if path == previous else load(spark, path, name))):
                job.ingest(self.spark, root, 'fixture-gold', 'dp3', '')
            output = load(self.spark, stage_path(root, 'fixture-gold', 'dp3'), 'features/feat_machine_10m')
            rows = output.orderBy('event_timestamp').select('machine_age_days').collect()
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0].machine_age_days, 30.0)
            self.assertAlmostEqual(rows[1].machine_age_days, 30.0 + 5 / 1440)

    def test_both_label_builders_fail_closed_for_unknown_status(self):
        """Unknown status receives no target, while exact one-hour failures still count."""
        from pipelines import bounded_features, features

        at = self.at
        snapshots = self.frame([('P', at, None), ('Q', at, 'unsupported'), ('R', at, 'operating')],
                               'machine_id string, event_timestamp timestamp, operating_status string')
        failures = self.frame([('f1', 'R', at), ('f2', 'R', at + timedelta(hours=1))],
                              'failure_id string, machine_id string, failure_start_ts timestamp')
        maintenance = self.frame([], 'maintenance_id string, machine_id string, start_ts timestamp')
        for module in (features, bounded_features):
            with self.subTest(module=module.__name__):
                result = module.label_snapshots(snapshots, failures, maintenance, self.config.end.isoformat())
                rows = {row.machine_id: row for row in result.collect()}
                self.assertEqual((rows['P'].label_status, rows['P'].failure_in_next_1h), ('stopped', None))
                self.assertEqual((rows['Q'].label_status, rows['Q'].failure_in_next_1h), ('stopped', None))
                self.assertEqual(rows['R'].failure_in_next_1h, 1)
                self.assertEqual(rows['R'].next_failure_ts.replace(tzinfo=timezone.utc), at + timedelta(hours=1))


if __name__ == '__main__':
    unittest.main()
