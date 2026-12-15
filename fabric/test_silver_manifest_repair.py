import copy
import json
import unittest

from silver_manifest_repair import rebuild_manifest, manifest_assignment

WS = '6b0aa155-8df2-4c63-b7f5-4480e7126d9b'
ONE = '11111111-1111-4111-8111-111111111111'
TWO = '22222222-2222-4222-8222-222222222222'


class ManifestRepairTests(unittest.TestCase):
    def setUp(self):
        self.old = dict(child='NB_Dynamics_Account', child_id=ONE, target='Dynamics.Account',
                        sql='existing reviewed SQL', source='existing source', definition_hash='a'*64)
        self.add = dict(child='NB_Dynamics_OptionsetMetadata', child_id=ONE,
                        target='Dynamics.OptionsetMetadata', source='LH_Dynamics.dbo.OptionsetMetadata',
                        sql='CREATE OR REPLACE MATERIALIZED LAKE VIEW Dynamics.OptionsetMetadata AS\nSELECT 1',
                        select_sql='SELECT 1', setup_sql=[], definition_hash='b'*64)
        value=dict(environment='dev', workspace_id=WS, views=[self.old], lane='dynamics')
        self.source='run_mode = "refresh"\nimport json\nMANIFEST = json.loads('+repr(json.dumps(value))+')\nexecute(spark, MANIFEST, run_mode)\n'
        self.args=dict(environment='dev', workspace_id=WS,
                       active_children=[self.old['child'],self.add['child']],
                       live_child_ids={self.old['child']:ONE,self.add['child']:TWO},
                       reviewed_additions=[self.add])

    def test_adds_only_missing_child_with_live_id_and_preserves_runtime(self):
        before=copy.deepcopy(self.args)
        source,audit=rebuild_manifest(self.source,**self.args)
        result=manifest_assignment(source)[2]
        self.assertEqual(result['views'][0],self.old)
        self.assertEqual(result['views'][1],dict(self.add,child_id=TWO))
        self.assertEqual(audit['addedChildren'],[self.add['child']])
        self.assertTrue(audit['runtimePreserved'])
        self.assertEqual(self.args,before)
        self.assertTrue(source.endswith('execute(spark, MANIFEST, run_mode)\n'))

    def test_missing_reviewed_definition_is_rejected(self):
        self.args['reviewed_additions']=[]
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_wrong_environment_is_rejected(self):
        self.args['environment']='prod'
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_actual_tst_label_is_preserved(self):
        source=self.source.replace('"environment": "dev"','"environment": "tst"')
        self.args['environment']='tst'
        changed,_=rebuild_manifest(source,**self.args)
        self.assertEqual(manifest_assignment(changed)[2]['environment'],'tst')

    def test_wrong_workspace_is_rejected(self):
        self.args['workspace_id']=TWO
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_missing_live_id_is_rejected(self):
        del self.args['live_child_ids'][self.add['child']]
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_existing_child_id_drift_is_rejected(self):
        self.args['live_child_ids'][self.old['child']]=TWO
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_duplicate_target_is_rejected(self):
        self.args['reviewed_additions'][0]['target']=self.old['target']
        self.args['reviewed_additions'][0]['sql']='CREATE OR REPLACE MATERIALIZED LAKE VIEW Dynamics.Account AS\nSELECT 1'
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_unrelated_ddl_is_rejected(self):
        self.args['reviewed_additions'][0]['sql']='CREATE TABLE dbo.NewTable (id int)'
        with self.assertRaises(ValueError):rebuild_manifest(self.source,**self.args)

    def test_dynamic_manifest_code_is_not_executed(self):
        source='MANIFEST = json.loads(open("private.json").read())\n'
        with self.assertRaises(ValueError):rebuild_manifest(source,**self.args)


if __name__=='__main__':unittest.main()
