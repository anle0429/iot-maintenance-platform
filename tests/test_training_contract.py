"""Check time-cut purge, validation tie breaks and portable logistic arithmetic with known answers."""

from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from tempfile import TemporaryDirectory
from unittest.mock import patch
import json,math,unittest
from pathlib import Path

from ml.protocol import PROTOCOL_SHA256,load_protocol
from ml.training_contract import inventory,save,score_portable,select_threshold,split_for_timestamp,verify_descriptor


class TrainingContractTests(unittest.TestCase):
    """Keep test labels outside threshold selection and preserve the exact cutoff exclusion."""

    def test_cutoff_and_label_availability(self):
        """A label available exactly at the cut is purged; the event at the cut enters validation."""
        p=load_protocol(Path('ml/protocols/medium-60d-v1.json'))
        self.assertEqual(split_for_timestamp('2026-11-11T22:00:00Z','2026-11-11T23:00:30Z',p),'train')
        self.assertIsNone(split_for_timestamp('2026-11-11T23:00:00Z','2026-11-12T00:00:00Z',p))
        self.assertEqual(split_for_timestamp('2026-11-12T00:00:00Z','2026-11-12T01:00:30Z',p),'validation')
        self.assertIsNone(split_for_timestamp('2026-11-30T00:00:00Z','2026-11-30T01:00:30Z',p))
        with self.assertRaises(ValueError):split_for_timestamp('2026-11-12T00:00:00','2026-11-12T01:00:30Z',p)

    def test_validation_tie_break(self):
        """F1 dominates precision; otherwise higher precision then higher threshold wins."""
        rows=[{'threshold':x/10,'f1':0.2,'precision':0.5} for x in range(1,10)]
        self.assertEqual(select_threshold(rows)['threshold'],0.9)
        rows[3]['precision']=0.9;self.assertEqual(select_threshold(rows)['threshold'],0.4)
        rows[1]['f1']=0.3;self.assertEqual(select_threshold(rows)['threshold'],0.2)
        with self.assertRaises(ValueError):select_threshold(rows[:-1])

    def test_portable_probability_zero_std_and_extremes(self):
        """Constant standardized inputs contribute zero; stable sigmoid handles both numerical extremes."""
        model={'features':list('abcdefgh'),'mean':[1]*8,'std':[2,0,1,1,1,1,1,1],
               'coefficients':[2,9999,0,0,0,0,0,0],'intercept':-1}
        self.assertAlmostEqual(score_portable([3,100,0,0,0,0,0,0],model),1/(1+math.exp(-1)))
        for intercept,answer in [(1000,1.0),(-1000,0.0)]:
            v=deepcopy(model);v['intercept']=intercept;self.assertEqual(score_portable([1]*8,v),answer)
        with self.assertRaises(ValueError):score_portable([float('nan')]*8,model)
        with self.assertRaises(ValueError):score_portable([1]*7,model)

    def test_cohort_descriptor_requires_inventory_for_its_read_path(self):
        """Reject missing, empty, duplicate and unrelated inventories before loading the cohort."""
        with TemporaryDirectory() as directory:
            root=Path(directory);descriptor=root/'descriptor.json'
            cohort=root/'cohort';cohort.mkdir();(cohort/'data.parquet').write_bytes(b'fixture')
            other=root/'other';other.mkdir();(other/'data.parquet').write_bytes(b'unbound')
            good={'path':str(cohort),'files':inventory(cohort)}
            base={'passed':True,'kind':'feast-cohort','protocol_sha256':PROTOCOL_SHA256,'path':str(cohort)}
            for fields in ({}, {'artifacts':[]}, {'artifacts':[{'path':str(root/'absent'),'files':{}}]},
                           {'artifacts':[{'path':str(other),'files':inventory(other)}]}, {'artifacts':[good,good]}):
                with self.subTest(fields=fields):
                    descriptor.write_text(json.dumps(base|fields),encoding='utf-8')
                    with self.assertRaises(ValueError):
                        verify_descriptor(descriptor,'feast-cohort')
            descriptor.write_text(json.dumps(base|{'artifacts':[good]}),encoding='utf-8')
            self.assertEqual(verify_descriptor(descriptor,'feast-cohort')['artifacts'],[good])

    def test_two_receipt_writers_cannot_replace_the_winner(self):
        """Pause one writer after the path check while another completes the same output."""
        with TemporaryDirectory() as directory, ThreadPoolExecutor(max_workers=1) as pool:
            path=Path(directory)/'receipt.json';checked=Event();finished=Event()
            actual_exists=Path.exists

            def pause(first_path):
                """Observe absence before pausing the first writer only."""
                result=actual_exists(first_path)
                if first_path==path and not checked.is_set():
                    checked.set()
                    if not finished.wait(10):
                        raise TimeoutError('Competing writer did not finish')
                return result

            with patch.object(Path,'exists',pause):
                waiting=pool.submit(save,path,{'writer':'first'})
                try:
                    self.assertTrue(checked.wait(10))
                    save(path,{'writer':'second'})
                finally:
                    finished.set()
                with self.assertRaises(ValueError):
                    waiting.result(timeout=10)
            self.assertEqual(json.loads(path.read_text()),{'writer':'second'})
            self.assertEqual(list(path.parent.iterdir()),[path])

    def test_split_model_and_holdout_require_the_declared_consumed_paths(self):
        """Check valid stage descriptors and reject a valid inventory of the wrong input."""
        with TemporaryDirectory() as directory:
            root=Path(directory);descriptor=root/'descriptor.json'
            for name in ('train/part.parquet','validation/part.parquet','test/part.parquet',
                         'trained/spark-model/metadata','trained/portable.json','evaluation/predictions/part.parquet'):
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'fixture')

            def artifact(name):
                """Bind a real fixture subtree to its file hashes."""
                path=root/name
                return {'path':str(path),'files':inventory(path)}

            cases=[
                ('temporal-split', {'split_paths':{n:str(root/n) for n in ('train','validation','test')},
                                    'artifacts':[artifact(n) for n in ('train','validation','test')]},
                 {'split_paths':{n:str(root/'train') for n in ('train','validation','test')}}),
                ('validation-selected-model', {'model_path':str(root/'trained/spark-model'),
                  'portable_path':str(root/'trained/portable.json'),'artifacts':[artifact('trained')]},
                 {'model_path':str(root/'test')}),
                ('holdout-evaluation', {'artifacts':[artifact('evaluation')]}, {'artifacts':[artifact('train')]}),
            ]
            for kind,valid,change in cases:
                with self.subTest(kind=kind):
                    body={'passed':True,'kind':kind,'protocol_sha256':PROTOCOL_SHA256}|valid
                    descriptor.write_text(json.dumps(body),encoding='utf-8')
                    self.assertEqual(verify_descriptor(descriptor,kind),body)
                    descriptor.write_text(json.dumps(body|change),encoding='utf-8')
                    with self.assertRaises(ValueError):
                        verify_descriptor(descriptor,kind)


if __name__=='__main__':unittest.main()
