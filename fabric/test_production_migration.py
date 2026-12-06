import base64
import copy
import json
import unittest

from production_migration import (report_fingerprint,notebook_parameters,
                                  set_notebook_parameters,promote_config,FabricAPI)
from build_bundle import notebook,DEFAULTS
from test_freshness import config
from test_export_engine import W,R,W2,R2
from export_engine import normalize_requirements


def part(path,value):
    return {'path':path,'payload':base64.b64encode(json.dumps(value).encode()).decode(),
            'payloadType':'InlineBase64'}


class ProductionMigrationTests(unittest.TestCase):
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
