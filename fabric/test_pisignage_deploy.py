import copy
import json
import unittest
from contextlib import contextmanager
from datetime import datetime, timezone

from pisignage_deploy import (DeliveryError, PARAMETERS, boolean, deliver_batch,
    validate_fresh_batch, validate_parameters, run_deployment, HostedApi, asset_filename)
from build_pisignage_deploy import pipeline, notebook, definition
from pisignage_promotion import code_hash, map_notebook, require_delivery_acceptance

NOW=datetime(2026,12,8,18,tzinfo=timezone.utc)


def fixture():
    p={**PARAMETERS,'SOURCE_WORKSPACE_ID':'11111111-1111-1111-1111-111111111111',
       'SOURCE_LAKEHOUSE_ID':'22222222-2222-2222-2222-222222222222',
       'CREDENTIAL_CONNECTION_ID':'33333333-3333-3333-3333-333333333333',
       'PLAYLIST_NAME':'TV','GROUP_NAME':'Pilot','GROUP_ID':'g1','RUN_ID':'batch','PIPELINE_RUN_ID':'job'}
    checks=[{'reportId':'report','datasetId':'model','checkName':'source','passed':True,'expectedDateCentral':'2026-12-08'}]
    manifest={'runId':'batch','pipelineRunId':'job','exportedAtUtc':NOW.isoformat(),'images':[{'imageName':'one.png','reportId':'report'}],
              'freshness':{'beforeExport':copy.deepcopy(checks),'beforePublication':copy.deepcopy(checks)}}
    config={'environment':'test','images':[{'imageName':'one.png'}],'freshnessChecks':[{'reportId':'report','datasetId':'model','watermarks':[{'name':'source'}]}]}
    images=[{'imageName':'one.png','payload':b'png','sha256':'a'*64}]
    return p,manifest,config,images


class Store:
    def __init__(self):self.data={}
    def optional(self,path):return copy.deepcopy(self.data.get(path))
    def write(self,path,value):self.data[path]=copy.deepcopy(value)
    @contextmanager
    def lock(self,key):yield


class Api:
    base='https://pisignage.com/api'
    def __init__(self, fail_upload=False):
        self.playlist={'name':'TV','assets':[{'filename':'old.png','duration':20}]}
        self.group={'_id':'g1','name':'Pilot','playlists':[{'name':'TV','settings':{'starttime':'07:00'}},{'name':'Other'}],'assets':['old.png','other.png']}
        self.mutations=[];self.fail_upload=fail_upload
    def get(self,path):
        if path.startswith('/playlists/'):return copy.deepcopy(self.playlist)
        if path=='/groups/g1':return copy.deepcopy(self.group)
        if path=='/groups':return [copy.deepcopy(self.group)]
        if path=='/files':return {'files':[]}
        if path.startswith('/files/'):return {'name':path.split('/')[-1]}
        if path.startswith('/players?'):return {'count':1,'pages':1,'objects':[{'name':'VinsonPi02','group':'g1','isConnected':True}]}
        raise AssertionError(path)
    def call(self,method,path,files=None):
        if self.fail_upload:raise DeliveryError('simulated upload failure')
        self.mutations.append(path)
        name,payload,_=files['assets']
        return {'data':[{'name':name,'size':len(payload)}]}
    def post(self,path,body):
        self.mutations.append(path)
        if path.startswith('/playlists/'):self.playlist=copy.deepcopy(body)
        if path=='/groups/g1':self.group=copy.deepcopy(body)


class Tests(unittest.TestCase):
    def test_documented_session_info_without_success_flag(self):
        class Response:
            status_code=200
            def json(self):return {'token':'test-token','userInfo':{'username':'test'}}
        class Session:
            headers={}
            def request(self,*args,**kwargs):return Response()
        client=HostedApi('https://pisignage.com/api','test','test',session=Session())
        self.assertEqual(client.session.headers['x-access-token'],'test-token')
    def test_asset_name_has_central_batch_timestamp_and_stable_repeat(self):
        p,m,c,images=fixture();m['exportedAtUtc']='2026-12-09T02:12:34Z'
        name=asset_filename(m,images[0])
        self.assertEqual(name,'fabric-tv-one-20261208-201234.png')
        self.assertEqual(name,asset_filename(m,images[0]))
        m['runId']='another-batch';self.assertEqual(name,asset_filename(m,images[0]))
    def test_existing_timestamp_name_blocks_before_upload(self):
        class Collision(Api):
            def get(self,path):
                return {'files':[asset_filename(m,images[0])]} if path=='/files' else super().get(path)
        p,m,c,images=fixture();p['DRY_RUN']=False;api=Collision()
        with self.assertRaises(DeliveryError):deliver_batch(api,Store(),m,images,p)
        self.assertEqual(api.mutations,[])
    def test_changed_accepted_manifest_is_held_for_reconciliation(self):
        p,m,c,images=fixture();p['DRY_RUN']=False;api=Api();store=Store()
        deliver_batch(api,store,m,images,p)
        m['exportedAtUtc']='2026-12-08T19:00:00Z'
        with self.assertRaises(DeliveryError):deliver_batch(api,store,m,images,p)
    def test_boolean_rejects_string(self):
        for value in ['false','true',0,1,None]:
            with self.assertRaises(ValueError):boolean(value)
    def test_roster_must_be_string_not_array(self):
        p,_,_,_=fixture();p['EXPECTED_PLAYER_NAMES_JSON']=['VinsonPi02']
        with self.assertRaises(ValueError):validate_parameters(p)
    def test_unassigned_staging_playlist_does_not_deploy_group(self):
        p,m,c,images=fixture();p.update(DRY_RUN=False,DEPLOY_GROUP=False)
        api=Api();api.group['playlists']=[{'name':'Production'}]
        result=deliver_batch(api,Store(),m,images,p)
        self.assertEqual(result['status'],'PlaylistAccepted');self.assertNotIn('/groups/g1',api.mutations)
    def test_staging_rejects_active_playlist(self):
        p,m,c,images=fixture();p['DEPLOY_GROUP']=False
        with self.assertRaises(DeliveryError):deliver_batch(Api(),Store(),m,images,p)
    def test_explicit_parameters(self):
        p,_,_,_=fixture();self.assertEqual(validate_parameters(p)['SLIDE_SECONDS'],20)
        p['SOURCE_LAKEHOUSE_ID']=''
        with self.assertRaises(ValueError):validate_parameters(p)
    def test_freshness_passes(self):
        p,m,c,_=fixture();validate_fresh_batch(m,c,p,NOW)
    def test_legacy_unnamed_watermark_matches_export_fallback(self):
        p,m,c,_=fixture();c['freshnessChecks'][0].pop('watermarks')
        for phase in ('beforeExport','beforePublication'):m['freshness'][phase][0]['checkName']='watermark-1'
        validate_fresh_batch(m,c,p,NOW)
    def test_missing_nested_watermark_blocks(self):
        p,m,c,_=fixture();c['freshnessChecks'][0]['watermarks'].append({'name':'second'})
        with self.assertRaises(DeliveryError):validate_fresh_batch(m,c,p,NOW)
    def test_previous_day_blocked(self):
        p,m,c,_=fixture();m['freshness']['beforePublication'][0]['expectedDateCentral']='2026-12-07'
        with self.assertRaises(DeliveryError):validate_fresh_batch(m,c,p,NOW)
    def test_missing_freshness_blocked(self):
        p,m,c,_=fixture();m.pop('freshness')
        with self.assertRaises(DeliveryError):validate_fresh_batch(m,c,p,NOW)
    def test_wrong_pipeline_batch_blocked(self):
        p,m,c,_=fixture();m['pipelineRunId']='other'
        with self.assertRaises(DeliveryError):validate_fresh_batch(m,c,p,NOW)
    def test_incomplete_images_blocked(self):
        p,m,c,_=fixture();c['images'].append({'imageName':'two.png'})
        with self.assertRaises(DeliveryError):validate_fresh_batch(m,c,p,NOW)
    def test_dry_run_no_remote_mutations(self):
        p,m,c,images=fixture();api=Api()
        result=deliver_batch(api,Store(),m,images,p)
        self.assertEqual(result['status'],'DryRunPassed');self.assertEqual(api.mutations,[])
    def test_live_retains_assets_schedule_and_repeat_safe(self):
        p,m,c,images=fixture();p['DRY_RUN']=False;api=Api();store=Store();schedule=copy.deepcopy(api.group['playlists'])
        self.assertEqual(deliver_batch(api,store,m,images,p)['status'],'DeploymentAccepted')
        self.assertEqual(api.group['playlists'],schedule);self.assertIn('old.png',api.group['assets'])
        self.assertEqual(api.playlist['assets'][0]['duration'],20)
        count=len(api.mutations)
        self.assertEqual(deliver_batch(api,store,m,images,p)['status'],'PreviouslyAccepted')
        self.assertEqual(len(api.mutations),count)
    def test_upload_failure_preserves_playlist_and_prevents_blind_retry(self):
        p,m,c,images=fixture();p['DRY_RUN']=False;api=Api(True);store=Store();before=copy.deepcopy(api.playlist)
        with self.assertRaises(DeliveryError):deliver_batch(api,store,m,images,p)
        self.assertEqual(api.playlist,before)
        with self.assertRaises(DeliveryError):deliver_batch(api,store,m,images,p)
    def test_unregistered_upload_preserves_previous_playlist(self):
        from unittest.mock import patch
        class Unregistered(Api):
            def get(self,path):return {} if path.startswith('/files/') else super().get(path)
        p,m,c,images=fixture();p['DRY_RUN']=False;api=Unregistered();before=copy.deepcopy(api.playlist)
        with patch('pisignage_deploy.time.sleep'):
            with self.assertRaises(DeliveryError):deliver_batch(api,Store(),m,images,p)
        self.assertEqual(api.playlist,before)
    def test_group_membership_is_checked(self):
        p,m,c,images=fixture();p['EXPECTED_PLAYER_NAMES_JSON']='["OtherPlayer"]'
        with self.assertRaises(DeliveryError):deliver_batch(Api(),Store(),m,images,p)
    def test_disabled_has_no_dependencies(self):
        self.assertEqual(run_deployment(None,{'ENABLED':False})['status'],'Disabled')
    def test_pipeline_bool_batch_and_failure_propagation(self):
        p,m,c,images=fixture()
        source={'properties':{'activities':[{'name':'Export_Report_Images_To_OneLake','type':'TridentNotebook','policy':{'retry':3,'retryIntervalInSeconds':900}}],
                'parameters':{'freshness_required':{},'freshness_retry_enabled':{}}}}
        template={'type':'InvokePipeline','typeProperties':{'operationType':'InvokeFabricPipeline'},'policy':{},'externalReferences':{'connection':'existing'}}
        out=pipeline(source,'notebook','workspace',p,template,'email')
        props=out['properties'];activity=next(a for a in props['activities'] if a['name']=='NB_PiSignage_Deploy')
        self.assertEqual(props['parameters']['pisignage_dry_run']['type'],'Bool')
        self.assertEqual(activity['typeProperties']['parameters']['DRY_RUN']['type'],'bool')
        self.assertEqual(activity['typeProperties']['parameters']['EXPECTED_PLAYER_NAMES_JSON']['value']['value'],
                         '@string(pipeline().parameters.pisignage_players_json)')
        self.assertIs(props['parameters']['pisignage_cleanup_enabled']['defaultValue'],True)
        self.assertIn('.runId',activity['typeProperties']['parameters']['RUN_ID']['value']['value'])
        self.assertEqual(activity['dependsOn'][0]['dependencyConditions'],['Succeeded'])
        self.assertEqual(sum(a['type']=='Fail' for a in props['activities']),2)
        self.assertEqual(source['properties']['activities'][0]['policy'],{'retry':3,'retryIntervalInSeconds':900})
        self.assertEqual(out,pipeline(out,'notebook','workspace',p,template,'email'))
    def test_promotion_requires_completed_dev_acceptance(self):
        with self.assertRaises(ValueError):require_delivery_acceptance({'apiDryRunPassed':True})
    def test_promotion_changes_only_reviewed_mappings(self):
        p,_,_,_=fixture();nb=notebook(p);expected=code_hash(nb)
        mapping={k:p[k] for k in ('SOURCE_WORKSPACE_ID','SOURCE_LAKEHOUSE_ID','REPORT_CONFIG_PATH','CREDENTIAL_CONNECTION_ID','GROUP_ID','PLAYLIST_NAME')}
        mapping['ENVIRONMENT']='prod'
        self.assertEqual(code_hash(map_notebook(nb,expected,mapping)),expected)
        with self.assertRaises(ValueError):map_notebook(nb,'changed',mapping)
    def test_notebook_has_no_default_lakehouse_binding(self):
        p,_,_,_=fixture();nb=notebook(p)
        self.assertNotIn('dependencies',nb['metadata'])
        for c in nb['cells']:
            if c['cell_type']=='code':compile(''.join(c['source']),'<notebook>','exec')
        self.assertEqual(definition(nb)['format'],'ipynb')


if __name__=='__main__':unittest.main()
