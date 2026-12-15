"""Contract tests use fake jobs; no Fabric calls or warehouse writes."""
import copy
import ast
import re
import unittest
from unittest.mock import patch
from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from urllib.parse import urlparse
from datetime import datetime, timezone

from crm_morning_controller import Controller, ControllerError, readiness, verify_batch, local_start, require
from build_crm_morning_controller import manual_pipeline, RUNTIME

DAY = '2026-12-14'
REQUEST = '11111111-1111-4111-8111-111111111111'


def job(key, hour, *, status='Completed', invoke='Manual', jid=None):
    return dict(id=jid or key+'-job', itemId=key, status=status, invokeType=invoke,
                startTimeUtc=f'{DAY}T{hour:02d}:00:00Z', jobType='Pipeline')


def manifest():
    checks = [dict(passed=True, dataDateCentral=DAY, expectedDateCentral=DAY)]
    return dict(runId='exact-tv-batch', pipelineRunId='tv-new', environment='test',
                status='Succeeded', images=[dict(imageName=f'{i}.png') for i in range(6)],
                modelRefreshes=[dict(datasetId=x, status='Completed', workspaceId='models')
                                for x in ('otd','warehouse')],
                freshness=dict(beforeExport=checks, beforePublication=checks),
                freshnessValidation=dict(mode='required', status='Passed'))


class API:
    def __init__(self):
        self.rows = dict(sap=[job('sap',11)], silver=[job('silver',13),job('silver',12,invoke='Scheduled',jid='six-am')],
                         gold=[],tv=[],gallery=[],controller=[])
        self.submissions=[];self.bad_marker=None;self.enabled=None;self.ambiguous=None;self.failed=None
    def jobs(self,key):return copy.deepcopy(self.rows[key])
    def schedules(self,key):return [dict(enabled=True)] if key==self.enabled else []
    def activities(self,key,run):
        markers=dict(sap='Publish_Batch',crm_sap='Publish_Batch',silver='Call Notebook RefreshMaterializedViews',gold='Verify_CRM_Publication',tv='Export_Report_Images_To_OneLake')
        return [dict(activityName=markers.get(key,''),status='Failed' if key==self.bad_marker else 'Succeeded')]
    def submit(self,key,parameters):
        self.submissions.append((key,copy.deepcopy(parameters)))
        if key==self.ambiguous:raise ControllerError('Submission response lost')
        self.rows[key]=[job(key,20,status='InProgress',jid=key+'-new')]
        return key+'-new'
    def job(self,key,jid):
        self.rows[key][0]['status']='Failed' if key==self.failed else 'Completed'
        return self.jobs(key)[0]


class Store:
    def __init__(self):self.records={};self.held=False;self.acquisitions=0;self.page=manifest()
    def optional(self,rid):return copy.deepcopy(self.records.get(rid))
    def save(self,row):self.records[row['requestId']]=copy.deepcopy(row)
    def acquire(self,rid):
        if self.held:raise ControllerError('Busy')
        self.held=True;self.acquisitions+=1;return rid
    def release(self,lock):self.held=False
    def export_for(self,tid,receipt):return copy.deepcopy(self.page),dict(runId='exact-tv-batch',status='Succeeded')


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.api,self.store=API(),Store();self.t=0
        self.profile=dict(environment='dev',ids=dict(gold='gold',tv='tv',gallery='gallery'),
                          exportEnvironment='test',modelWorkspaceId='models',modelIds=['otd','warehouse'])
        self.now=datetime(2026,12,15,2,tzinfo=timezone.utc) # Dec 14, 8 PM Central
        self.runner=Controller(self.api,self.store,self.profile,clock=lambda:self.now,
                               sleep=self.sleep,monotonic=lambda:self.t,context=dict(isForInteractive=True))
    def sleep(self,seconds):self.t+=seconds
    def run_manual(self,**kw):return self.runner.run(run_mode='manual',execute=True,request_id=REQUEST,wait_seconds=0,**kw)

    def test_manual_after_hours_runs_whole_chain_and_exact_batch(self):
        result=self.run_manual()
        self.assertEqual([x[0] for x in self.api.submissions],['gold','tv','gallery'])
        tv=self.api.submissions[1][1];gallery=self.api.submissions[2][1]
        self.assertEqual(tv,dict(refresh_models_before_export='true',freshness_required='true',freshness_override=False,freshness_final_fallback_enabled=False))
        self.assertEqual(gallery,dict(BATCH_ID='exact-tv-batch',RESOLVE_LATEST_BATCH=False,ALLOW_WARNING_BATCH=False))
        self.assertEqual(result['status'],'Completed');self.assertEqual(result['imageCount'],6)
        self.assertFalse(self.store.held)

    def test_manual_preview_is_read_only(self):
        result=self.runner.run(run_mode='manual',execute=False)
        self.assertTrue(result['readiness']['ready']);self.assertFalse(result['execute'])
        self.assertEqual(self.api.submissions,[]);self.assertEqual(self.store.acquisitions,0)

    def test_optional_failed_dynamics_skips_gold_and_hands_off_exact_batch(self):
        self.api.rows['silver']=[job('silver',14,status='Failed')]
        result=self.run_manual(dynamics_required=False)
        self.assertEqual([x[0] for x in self.api.submissions],['tv','gallery'])
        self.assertEqual(result['stages']['gold']['status'],'Skipped')
        self.assertEqual(result['otdDataStatus'],'LatestAvailable')
        self.assertNotIn('silver',result['upstream'])
        self.assertIn('is Failed',result['advisories'][0])
        self.assertEqual(self.api.submissions[1][1]['BATCH_ID'],'exact-tv-batch')
        self.assertEqual(self.api.submissions[0][1]['freshness_required'],'true')

    def test_optional_active_dynamics_does_not_launch_gold(self):
        self.api.rows['silver']=[job('silver',14,status='InProgress')]
        result=self.run_manual(dynamics_required='false')
        self.assertEqual(result['otdDataStatus'],'LatestAvailable')
        self.assertEqual([x[0] for x in self.api.submissions],['tv','gallery'])

    def test_optional_dynamics_keeps_sap_mandatory(self):
        self.api.rows['sap']=[job('sap',14,status='Failed')]
        with self.assertRaises(ControllerError):self.run_manual(dynamics_required=False)
        self.assertEqual(self.api.submissions,[])

    def test_optional_dynamics_api_failure_is_recorded_without_claiming_success(self):
        jobs=self.api.jobs
        def unavailable(key):
            if key=='silver':raise ControllerError('Fabric HTTP 403')
            return jobs(key)
        self.api.jobs=unavailable
        result=self.run_manual(dynamics_required=False)
        self.assertEqual(result['otdDataStatus'],'LatestAvailable')
        self.assertTrue(any('could not be verified' in a for a in result['advisories']))
        self.assertNotIn('silver',result['upstream'])

    def test_optional_dynamics_keeps_warehouse_date_mandatory(self):
        self.api.rows['silver']=[]
        self.store.page['freshness']['beforePublication'][0]['dataDateCentral']='2026-12-13'
        with self.assertRaises(ControllerError):self.run_manual(dynamics_required=False)
        self.assertEqual([x[0] for x in self.api.submissions],['tv'])
        self.assertTrue(self.store.held)

    def test_dev_crm_cannot_borrow_production_sap_proof(self):
        self.profile['crmSapKey']='crm_sap'
        self.api.rows['crm_sap']=[job('crm_sap',14,status='Failed')]
        result=self.run_manual(dynamics_required=False)
        self.assertEqual([x[0] for x in self.api.submissions],['tv','gallery'])
        self.assertNotIn('crm_sap',result['upstream'])
        self.assertTrue(any('crm_sap' in a for a in result['advisories']))

    def test_healthy_optional_dynamics_still_runs_verified_gold(self):
        result=self.run_manual(dynamics_required=False)
        self.assertEqual([x[0] for x in self.api.submissions],['gold','tv','gallery'])
        self.assertEqual(result['otdDataStatus'],'CRMPublicationVerified')

    def test_optional_scheduled_missing_six_am_skips_gold(self):
        self.api.rows['silver']=self.api.rows['silver'][:1]
        self.now=datetime(2026,12,14,14,tzinfo=timezone.utc)
        self.runner.context=dict(isForInteractive=False)
        self.api.rows['controller']=[job('controller',13,status='InProgress',invoke='Scheduled')]
        result=self.runner.run(dynamics_required=False)
        self.assertEqual([x[0] for x in self.api.submissions],['tv','gallery'])
        self.assertTrue(any('6 AM' in a for a in result['advisories']))

    def test_optional_dynamics_does_not_hide_submitted_gold_failure(self):
        self.api.failed='gold'
        with self.assertRaises(ControllerError):self.run_manual(dynamics_required=False)
        self.assertEqual([x[0] for x in self.api.submissions],['gold'])
        self.assertTrue(self.store.held)

    def test_interactive_default_cannot_borrow_scheduled_job(self):
        self.api.rows['controller']=[job('controller',13,status='InProgress',invoke='Scheduled')]
        result=self.runner.run()
        self.assertFalse(result['execute']);self.assertEqual(self.api.submissions,[])

    def test_manual_rejects_active_scheduled_controller(self):
        self.api.rows['controller']=[job('controller',13,status='InProgress',invoke='Scheduled')]
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertFalse(self.store.held);self.assertEqual(self.api.submissions,[])

    def test_failed_latest_sap_never_falls_back_to_old_success(self):
        self.api.rows['sap'].insert(0,job('sap',14,status='Failed',jid='new-failed'))
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(self.api.submissions,[]);self.assertEqual(self.store.acquisitions,0)

    def test_manual_accepts_exact_verified_same_day_silver_without_timer(self):
        self.api.rows['silver']=self.api.rows['silver'][:1]
        result=self.run_manual()
        self.assertEqual(result['status'],'Completed')
        self.assertEqual(result['upstream']['silver'],'silver-job')
        self.assertEqual(result['silverEvidencePolicy'],'exact_latest_same_day')

    def test_scheduled_still_requires_scheduled_six_am_silver(self):
        self.api.rows['silver']=self.api.rows['silver'][:1]
        gate=readiness(self.api,self.now.astimezone(local_start(job('sap',11)).tzinfo).date())
        self.assertFalse(gate['ready'])
        self.assertIn('silver: scheduled 6 AM Central evidence is missing',gate['blockers'])

    def test_manual_rejects_failed_latest_silver_even_with_old_success(self):
        self.api.rows['silver'].insert(0,job('silver',14,status='Failed',jid='new-failed'))
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(self.api.submissions,[])

    def test_manual_requires_successful_silver_refresh_activity(self):
        self.api.rows['silver']=self.api.rows['silver'][:1]
        self.api.bad_marker='silver'
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(self.api.submissions,[])

    def test_missing_required_activity_blocks(self):
        self.api.bad_marker='sap'
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(self.api.submissions,[])

    def test_active_child_and_enabled_timer_block(self):
        for enabled in (False,True):
            self.setUp()
            if enabled:self.api.enabled='gallery'
            else:self.api.rows['tv']=[job('tv',15,status='InProgress')]
            with self.assertRaises(ControllerError):self.run_manual()
            self.assertEqual(self.api.submissions,[])

    def test_ambiguous_submission_is_not_retried_and_lock_is_kept(self):
        self.api.ambiguous='gold'
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(len(self.api.submissions),1);self.assertTrue(self.store.held)
        self.assertEqual(self.store.records[REQUEST]['status'],'NeedsReconciliation')

    def test_failed_tv_stops_gallery_and_retains_lock(self):
        self.api.failed='tv'
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual([x[0] for x in self.api.submissions],['gold','tv']);self.assertTrue(self.store.held)

    def test_wrong_provenance_and_stale_batch_block_gallery(self):
        for field,value in [('pipelineRunId','another-run'),('environment','prod')]:
            self.setUp();self.store.page[field]=value
            with self.assertRaises(ControllerError):self.run_manual()
            self.assertEqual(len(self.api.submissions),2)
        self.setUp();self.store.page['freshness']['beforeExport'][0]['dataDateCentral']='2026-12-13'
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(len(self.api.submissions),2)

    def test_warning_batch_and_missing_model_refresh_block_gallery(self):
        for warning in (True,False):
            self.setUp()
            if warning:self.store.page['freshnessValidation']['mode']='manual_override'
            else:self.store.page['modelRefreshes'].pop()
            with self.assertRaises(ControllerError):self.run_manual()
            self.assertEqual(len(self.api.submissions),2)

    def test_completed_request_id_does_not_submit_again(self):
        self.run_manual();result=self.run_manual()
        self.assertEqual(result['status'],'AlreadyCompleted');self.assertEqual(len(self.api.submissions),3)

    def test_scheduled_mode_keeps_same_day_guard(self):
        self.now=datetime(2026,12,14,14,tzinfo=timezone.utc)
        self.runner.context=dict(isForInteractive=False)
        self.api.rows['controller']=[job('controller',13,status='InProgress',invoke='Scheduled')]
        self.api.rows['gold']=[job('gold',13)]
        with self.assertRaises(ControllerError):self.runner.run()
        self.assertEqual(self.api.submissions,[])

    def test_scheduled_mode_still_launches_with_saved_execute_false(self):
        self.now=datetime(2026,12,14,14,tzinfo=timezone.utc)
        self.runner.context=dict(isForInteractive=False)
        self.api.rows['controller']=[job('controller',13,status='InProgress',invoke='Scheduled')]
        result=self.runner.run()
        self.assertEqual(result['status'],'Completed')
        self.assertEqual([x[0] for x in self.api.submissions],['gold','tv','gallery'])

    def test_unsafe_profile_fails_before_gold(self):
        self.profile['tvOverrides']=dict(freshness_override=True)
        with self.assertRaises(ControllerError):self.run_manual()
        self.assertEqual(self.api.submissions,[])

    def test_scheduled_mode_keeps_clock_window(self):
        self.runner.context=dict(isForInteractive=False)
        self.api.rows['controller']=[job('controller',13,status='InProgress',invoke='Scheduled')]
        with self.assertRaises(ControllerError):self.runner.run()
        self.assertEqual(self.api.submissions,[])

    def test_chicago_date_and_summer_time(self):
        self.assertEqual(local_start(dict(startTimeUtc='2026-12-15T02:00:00Z')).date().isoformat(),DAY)
        self.assertEqual(local_start(dict(startTimeUtc='2026-07-14T12:00:00Z')).hour,7)

    def test_one_click_launcher_defaults_to_preview_and_no_retry(self):
        result=manual_pipeline('6b0aa155-8df2-4c63-b7f5-4480e7126d9b',REQUEST)['properties']
        self.assertIs(result['parameters']['EXECUTE']['defaultValue'],False)
        self.assertIs(result['parameters']['DYNAMICS_REQUIRED']['defaultValue'],False)
        self.assertIs(result['parameters']['VALIDATION_ONLY']['defaultValue'],False)
        self.assertEqual(result['concurrency'],1)
        self.assertEqual(result['activities'][0]['policy']['retry'],0)
        self.assertEqual(result['activities'][0]['typeProperties']['parameters']['RUN_MODE']['value'],'manual')

    def test_launcher_rejects_unmapped_workspace(self):
        with self.assertRaises(ValueError):manual_pipeline('unknown',REQUEST)


class RuntimeProfileTests(unittest.TestCase):
    def profile(self,workspace,validation=False,mode='manual'):
        fake=SimpleNamespace(runtime=SimpleNamespace(context=dict(currentWorkspaceId=workspace,currentNotebookId=REQUEST)))
        scope=dict(RUN_MODE=mode,REQUEST_ID=REQUEST,VALIDATION_ONLY=validation)
        with patch.dict('sys.modules',dict(notebookutils=fake,requests=SimpleNamespace())),redirect_stdout(StringIO()):
            exec(compile(RUNTIME.split('class FabricAPI:')[0],'runtime-profile','exec'),scope)
        return scope

    def test_production_validation_is_isolated_and_delivery_is_off(self):
        p=self.profile('1c4fa557-f851-45a5-9cb1-9265902af95a',True)['profile']
        self.assertEqual(p['executionScope'],'Validation')
        self.assertEqual(p['tvOverrides']['environment'],'prod')
        self.assertIn('/validation/crm-controller/',p['tvOverrides']['output_files_path'])
        self.assertIs(p['tvOverrides']['pisignage_enabled'],False)
        for k in ('SEND_GALLERY_EMAIL','CAROUSEL_CLEANUP_ENABLED','CAROUSEL_DELETE_ENABLED'):
            self.assertIs(p['galleryOverrides'][k],False)
        self.assertEqual(p['galleryOverrides']['CAROUSEL_FOLDER_PATH'],'Shared Documents/CRMControllerProdValidation')
        self.assertNotEqual(p['galleryOverrides']['SHAREPOINT_HTML_FILENAME'],'power-bi-gallery-latest.html')

    def test_production_daily_keeps_existing_child_defaults(self):
        result=self.profile('1c4fa557-f851-45a5-9cb1-9265902af95a')
        self.assertEqual(result['profile']['executionScope'],'Daily')
        self.assertEqual(result['export_files'],'Files/TV-Display')
        self.assertNotIn('tvOverrides',result['profile'])
        self.assertNotIn('galleryOverrides',result['profile'])

    def test_dev_stays_isolated_and_crm_proof_is_separate(self):
        p=self.profile('6b0aa155-8df2-4c63-b7f5-4480e7126d9b')['profile']
        self.assertEqual(p['executionScope'],'Validation')
        self.assertEqual(p['tvOverrides']['environment'],'test')
        self.assertEqual(p['crmSapKey'],'crm_sap')
        self.assertNotEqual(p['ids']['sap'],p['ids']['crm_sap'])

    def test_scheduled_validation_flag_is_rejected(self):
        with self.assertRaises(ControllerError):self.profile('1c4fa557-f851-45a5-9cb1-9265902af95a',True,'scheduled')

    def test_unknown_workspace_is_rejected(self):
        with self.assertRaises(ControllerError):self.profile('unknown')


class RuntimeBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.dev='6b0aa155-8df2-4c63-b7f5-4480e7126d9b'
        self.prod='1c4fa557-f851-45a5-9cb1-9265902af95a'
        self.sap='104dbb97-c36d-4a92-ad5d-6d86f30eb582'
        self.calls=[]
        def request(method,url,**kw):
            self.calls.append((method,url))
            return SimpleNamespace(status_code=200,json=lambda:dict(value=[]))
        scope=dict(workspace=self.dev,profile=dict(sourceWorkspaces=dict(sap=self.prod),
                   ids=dict(sap=self.sap,crm_sap='dev-sap')),urlparse=urlparse,re=re,require=require,
                   requests=SimpleNamespace(request=request),
                   notebookutils=SimpleNamespace(credentials=SimpleNamespace(getToken=lambda audience:'test-token')))
        cls=next(n for n in ast.parse(RUNTIME).body if isinstance(n,ast.ClassDef) and n.name=='FabricAPI')
        exec(compile(ast.Module(body=[cls],type_ignores=[]),'runtime-boundary','exec'),scope)
        self.api=scope['FabricAPI']()

    def test_read_actual_model_sap_without_repointing_dev_crm(self):
        self.assertTrue(self.api.root('sap').endswith('/'+self.prod+'/items/'+self.sap))
        self.assertTrue(self.api.root('crm_sap').endswith('/'+self.dev+'/items/dev-sap'))
        self.api.jobs('sap')
        self.assertEqual(len(self.calls),1)

    def test_cross_workspace_pipeline_submission_is_denied(self):
        url=self.api.root('sap')+'/jobs/instances?jobType=Pipeline'
        with self.assertRaises(ControllerError):self.api.request('POST',url,{},safe=True)
        self.assertEqual(self.calls,[])

    def test_cross_workspace_unrelated_read_is_denied(self):
        url='https://api.fabric.microsoft.com/v1/workspaces/'+self.prod+'/items/unrelated/jobs/instances'
        with self.assertRaises(ControllerError):self.api.request('GET',url,safe=True)
        self.assertEqual(self.calls,[])

    def test_source_activity_query_is_allowed_only_as_safe_read(self):
        url='https://api.fabric.microsoft.com/v1/workspaces/'+self.prod+'/datapipelines/pipelineruns/'+REQUEST+'/queryactivityruns'
        with self.assertRaises(ControllerError):self.api.request('POST',url,{})
        self.api.request('POST',url,{},safe=True)
        self.assertEqual(len(self.calls),1)


if __name__=='__main__':unittest.main()
