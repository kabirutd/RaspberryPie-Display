import copy
import unittest
from build_bundle import DEFAULTS,notebook,pipeline
from test_freshness import config
from test_export_engine import W,R,W2,R2
from production_migration import notebook_parameters
from release_promotion import (notebook_for_target,config_for_target,pipeline_for_target,
                               release_hashes,require_tested_dev_release,pipeline_definition)


class ReleasePromotionTests(unittest.TestCase):
    def test_code_update_does_not_include_schedule_or_platform_metadata(self):
        nb,pl,cfg,m=self.fixture()
        result=pipeline_definition(pl)
        self.assertEqual([p['path'] for p in result['parts']],['pipeline-content.json'])
        import base64,json
        self.assertEqual(json.loads(base64.b64decode(result['parts'][0]['payload'])),pl)

    def fixture(self):
        nb=notebook(DEFAULTS);pl=pipeline(DEFAULTS,W,R);cfg=config()
        cfg['images']=[{'imageName':'one.png'}]
        evidence=[{'checkName':name,'passed':True} for name in ['SAP','WorkOrder','Warehouse']]
        evidence.append({'checkName':'eps-planning-load','passed':True,'sourceVerification':{'passed':True}})
        cfg['freshnessChecks'][0]['watermarks']=[{'name':e['checkName'],
            **({'sourceSnapshot':{'reviewed':True}} if e['checkName']=='eps-planning-load' else {})} for e in evidence]
        for e in evidence:e.update(reportId=R,datasetId=R2)
        manifest={'status':'Succeeded','environment':'test','pipelineRunId':'dev-job',
                  'images':[{'imageName':'one.png'}],
                  'freshness':{'beforeExport':copy.deepcopy(evidence),'beforePublication':copy.deepcopy(evidence)}}
        return nb,pl,cfg,manifest

    def test_parameter_mapping_preserves_runtime_logic_and_clears_dev_bindings(self):
        nb,pl,cfg,m=self.fixture()
        target=notebook_for_target(nb,{'environment':'prod','config_workspace_id':W2})
        self.assertEqual(target['cells'][2]['source'],nb['cells'][2]['source'])
        self.assertEqual(notebook_parameters(target)['environment'],'prod')
        self.assertEqual(notebook_parameters(target)['auth_mode'],'notebook')
        with self.assertRaises(ValueError):notebook_for_target(nb,{'auth_mode':'service_principal'})

    def test_pipeline_maps_only_explicit_target_and_retains_retry_guard(self):
        nb,pl,cfg,m=self.fixture();params=notebook_parameters(nb)
        target=pipeline_for_target(pl,params,W2,R2)
        self.assertEqual(target['properties']['activities'][0]['typeProperties']['notebookId'],R2)
        self.assertEqual(target['properties']['activities'][0]['policy'],pl['properties']['activities'][0]['policy'])
        self.assertEqual(pl['properties']['activities'][0]['typeProperties']['notebookId'],R)

    def test_additional_activity_connection_or_unbounded_retry_requires_review(self):
        for change in ['activity','connection','retry']:
            nb,pl,cfg,m=self.fixture();a=pl['properties']['activities'][0]
            if change=='activity':pl['properties']['activities'].append(copy.deepcopy(a))
            elif change=='connection':a['externalReferences']={'connection':'new-identity'}
            else:a['policy']['retry']=99
            with self.subTest(change=change),self.assertRaises(ValueError):
                pipeline_for_target(pl,notebook_parameters(nb),W2,R2)

    def test_config_mapping_preserves_source_receipts_and_model_binding(self):
        nb,pl,cfg,m=self.fixture();cfg['images']=[{'workspaceId':W,'reportId':R,'imageName':'one.png'}]
        cfg['freshnessChecks'][0]['sourceSnapshot']={'sourceReceiptPath':'reviewed-source'}
        target=config_for_target(cfg,W2,{R:R2},'prod')
        self.assertEqual(target['images'][0]['reportId'],R2)
        self.assertEqual(target['freshnessChecks'][0]['datasetId'],cfg['freshnessChecks'][0]['datasetId'])
        self.assertEqual(target['freshnessChecks'][0]['sourceSnapshot'],cfg['freshnessChecks'][0]['sourceSnapshot'])

    def test_only_the_unchanged_successfully_tested_dev_release_can_promote(self):
        nb,pl,cfg,m=self.fixture();fingerprint=release_hashes(nb,pl,cfg)
        self.assertEqual(require_tested_dev_release(fingerprint,nb,pl,cfg,m,'dev-job'),fingerprint)
        for change in ['code','config','pipeline','job','status','image','freshness','receipt']:
            a,b,c,d=map(copy.deepcopy,[nb,pl,cfg,m])
            if change=='code':a['cells'][2]['source'].append('\n# untested change\n')
            elif change=='config':c['untested']=True
            elif change=='pipeline':b['properties']['concurrency']=2
            elif change=='job':d['pipelineRunId']='another-job'
            elif change=='status':d['status']='Failed'
            elif change=='image':d['images']=[]
            elif change=='freshness':d['freshness']['beforePublication'][0]['passed']=False
            else:d['freshness']['beforeExport'][-1]['sourceVerification']['passed']=False
            with self.subTest(change=change),self.assertRaises(RuntimeError):
                require_tested_dev_release(fingerprint,a,b,c,d,'dev-job')


if __name__=='__main__':unittest.main()
