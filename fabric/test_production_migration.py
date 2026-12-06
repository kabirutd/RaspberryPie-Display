import base64
import copy
import json
import unittest
import hashlib
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime,timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlsplit
from urllib.request import url2pathname

from production_migration import (ProductionMigration,report_fingerprint,notebook_parameters,
                                  set_notebook_parameters,promote_config,FabricAPI)
from build_bundle import notebook,DEFAULTS
from test_freshness import config
from test_export_engine import W,R,W2,R2
from export_engine import normalize_requirements


def part(path,value):
    return {'path':path,'payload':base64.b64encode(json.dumps(value).encode()).decode(),
            'payloadType':'InlineBase64'}


class Files:
    def __init__(self,corrupt=False): self.values={}; self.corrupt=corrupt
    def exists(self,path): return path in self.values
    def mkdirs(self,path): pass
    def put(self,path,value,overwrite): self.values[path]=value.encode(); return True
    def cp(self,source,target,recursive):
        payload=(Path(url2pathname(urlsplit(source).path)).read_bytes()
                 if source.startswith('file:') else self.values[source])
        if target.startswith('file:'): Path(url2pathname(urlsplit(target).path)).write_bytes(payload)
        else: self.values[target]=b'corrupt' if self.corrupt and '/validation/' not in target else payload
        return True


class ProductionMigrationTests(unittest.TestCase):
    def test_dev_schedule_handoff_preserves_required_configuration_and_execution_data(self):
        migration=ProductionMigration.__new__(ProductionMigration)
        original={'id':'dev-schedule','enabled':True,'configuration':{'type':'Daily','times':['07:00']},
                  'executionData':{'parameters':{'environment':'test'}}}
        state=copy.deepcopy(original)
        calls=[]
        def request(method,url,payload=None):
            if method=='PATCH':
                self.assertEqual(payload,{'enabled':False,'configuration':original['configuration'],
                                          'executionData':original['executionData']})
                calls.append(payload)
                state.update(payload)
            return SimpleNamespace(json=lambda:{'value':[copy.deepcopy(state)]})
        migration.api=SimpleNamespace(request=request)
        migration.dev='dev'
        migration.settings={'sourcePipeline':'pipeline'}
        migration.record={'phase':'ProductionExportScheduled','sourceScheduleBefore':{'value':[original]}}
        migration.save=lambda:None
        migration.disable_dev_export_schedule()
        self.assertEqual(len(calls),1)
        self.assertTrue(migration.record['devExportScheduleDisabled'])
        self.assertFalse(migration.record['devScheduleReadback']['value'][0]['enabled'])

    def publication_fixture(self,corrupt=False):
        migration=ProductionMigration.__new__(ProductionMigration)
        migration.root='abfss://test/Files/TV-Display'
        migration.utils=SimpleNamespace(fs=Files(corrupt))
        migration.record={'exportTest':{'passed':True,'batchId':'accepted'}}
        migration.save=lambda:None
        payload=b'verified-acceptance-payload'
        evidence={'passed':True,'expectedDateCentral':datetime.now(timezone.utc).astimezone(ZoneInfo('America/Chicago')).date().isoformat()}
        manifest={'runId':'accepted','images':[{'imageName':'a.png','relativePath':'runs/accepted/images/a.png',
            'bytes':len(payload),'sha256':hashlib.sha256(payload).hexdigest()}],
            'freshness':{'beforeExport':[evidence],'beforePublication':[evidence]}}
        migration.write(migration.root+'/config/reports.prod.json',{'images':[{'imageName':'a.png'}]})
        migration.write(migration.root+'/validation/production-acceptance/runs/accepted/manifest.json',manifest)
        migration.utils.fs.values[migration.root+'/validation/production-acceptance/runs/accepted/images/a.png']=payload
        return migration

    def test_copy_acceptance_publishes_only_verified_bytes(self):
        migration=self.publication_fixture()
        result=migration.publish_accepted_test()
        self.assertEqual(result['runId'],'accepted')
        self.assertTrue(migration.record['publishedBatch']['allCopiedHashesVerified'])
        self.assertTrue(migration.utils.fs.exists(migration.root+'/runs/accepted/_SUCCESS.json'))
        self.assertEqual(migration.publish_accepted_test(),result)

    def test_corrupt_copy_and_other_existing_batch_never_replace_pointer(self):
        migration=self.publication_fixture(corrupt=True)
        with self.assertRaises(RuntimeError): migration.publish_accepted_test()
        self.assertFalse(migration.utils.fs.exists(migration.root+'/latest.json'))
        self.assertFalse(migration.utils.fs.exists(migration.root+'/runs/accepted/_SUCCESS.json'))
        migration=self.publication_fixture()
        migration.write(migration.root+'/latest.json',{'runId':'another-good-batch'})
        with self.assertRaises(RuntimeError): migration.publish_accepted_test()
        self.assertEqual(migration.read(migration.root+'/latest.json')['runId'],'another-good-batch')

    def test_scheduling_requires_a_published_verified_batch(self):
        migration=self.publication_fixture()
        migration.record['modelDefinitionsUnchanged']=True
        with self.assertRaises(RuntimeError): migration.enable_schedule()
    def test_fingerprint_ignores_binding_and_item_metadata_but_not_report_content(self):
        original={'parts':[part('.platform',{'id':1}),part('definition.pbir',{'model':1}),
            part('definition/pages/a/page.json',{'name':'a','x':1})]}
        moved=copy.deepcopy(original)
        moved['parts'][0]=part('.platform',{'id':2})
        moved['parts'][1]=part('definition.pbir',{'model':2})
        self.assertEqual(report_fingerprint(original),report_fingerprint(moved))
        moved['parts'][2]=part('definition/pages/a/page.json',{'name':'a','x':2})
        self.assertNotEqual(report_fingerprint(original),report_fingerprint(moved))

    def test_production_config_remaps_reports_and_rules_without_replacing_models(self):
        data=config()
        data['images']=normalize_requirements(data)
        result=promote_config(data,W2,{R:R2},{R:[{'name':'EPS','query':'EVALUATE ROW("DataAsOf",1)'}]})
        self.assertEqual(result['environment'],'prod')
        self.assertTrue(all(r['reportId']==R2 and r['workspaceId']==W2 for r in result['images']))
        rule=result['freshnessChecks'][0]
        self.assertEqual(rule['reportWorkspaceId'],W2)
        self.assertEqual(rule['reportId'],R2)
        self.assertEqual(rule['datasetId'],data['freshnessChecks'][0]['datasetId'])
        self.assertEqual(len(rule['watermarks']),2)
        self.assertEqual(data['environment'] if 'environment' in data else 'test','test')
        self.assertEqual(data['freshnessChecks'][0]['reportId'],R)

    def test_authoring_diagram_and_unused_theme_are_not_rendering_content(self):
        definition={'parts':[part('definition/report.json',{'theme':'Active'}),
            part('StaticResources/SharedResources/BaseThemes/Active.json',{'color':'red'})]}
        extra=copy.deepcopy(definition)
        extra['parts'] += [part('semanticModelDiagramLayout.json',{'layout':1}),
                          part('StaticResources/SharedResources/BaseThemes/Unused.json',{'color':'blue'})]
        self.assertEqual(report_fingerprint(definition),report_fingerprint(extra))
        extra['parts'][1]=part('StaticResources/SharedResources/BaseThemes/Active.json',{'color':'green'})
        self.assertNotEqual(report_fingerprint(definition),report_fingerprint(extra))

    def test_notebook_drops_dev_bindings_and_outputs_preserves_retry_defaults(self):
        nb=notebook(DEFAULTS)
        nb['metadata']['dependencies']={'lakehouse':{'default_lakehouse':W}}
        nb['cells'][1]['outputs']=[{'text':'private output'}]
        promoted=set_notebook_parameters(nb,{'environment':'prod','output_workspace_id':W2})
        self.assertNotIn('dependencies',promoted['metadata'])
        self.assertEqual(notebook_parameters(promoted)['freshness_retry_cutoff'],'09:00')
        self.assertEqual(notebook_parameters(promoted)['environment'],'prod')
        self.assertFalse(promoted['cells'][1]['outputs'])
        self.assertEqual(notebook_parameters(nb)['environment'],'test')

    def test_api_prohibits_model_or_warehouse_mutations_and_unknown_hosts(self):
        api=FabricAPI.__new__(FabricAPI)
        for url in ['https://evil.example/api','http://api.fabric.microsoft.com/v1/test',
                    'https://api.fabric.microsoft.com/v1/workspaces/'+W+'/warehouses/'+R+'/updateDefinition',
                    'https://api.fabric.microsoft.com/v1/workspaces/'+W+'/semanticModels/'+R+'/updateDefinition']:
            with self.subTest(url=url),self.assertRaises(ValueError): api.request('POST',url,{})


if __name__=='__main__': unittest.main()
