import copy
import unittest
from datetime import timedelta
from unittest.mock import patch
from export_engine import (ExportError, StaleDataError, run_exports, check_freshness,
                           validate_stale_dates)
from test_freshness import Client, config, clock
from test_morning_retries import Store
from test_export_engine import W, R, R2, W2
from test_pisignage_deploy import fixture, NOW
from pisignage_deploy import validate_fresh_batch, DeliveryError, validate_parameters
from build_bundle import RUNTIME, DEFAULTS
from export_engine import PowerBIClient
from test_export_engine import Session, Response


class FinalFallbackTests(unittest.TestCase):
    def test_model_refresh_waits_for_own_request_and_rejects_failed_refresh(self):
        refresh_id=R2
        accepted=Response(status=202);accepted.headers={'Location':'https://api.powerbi.com/v1.0/myorg/groups/'+W+'/datasets/'+R+'/refreshes/'+refresh_id}
        completed=Response(data={'value':[{'requestId':R,'status':'Completed'},{'requestId':refresh_id,'status':'Completed'}]})
        client=PowerBIClient(lambda:'fake',Session(accepted,completed))
        self.assertEqual(client.refresh_model(W,R)['requestId'],refresh_id)
        accepted.headers={'RequestId':refresh_id}
        client=PowerBIClient(lambda:'fake',Session(accepted,completed))
        self.assertEqual(client.refresh_model(W,R)['requestId'],refresh_id)
        failed=Response(data={'value':[{'requestId':refresh_id,'status':'Failed'}]})
        client=PowerBIClient(lambda:'fake',Session(accepted,failed))
        with self.assertRaises(ExportError):client.refresh_model(W,R)

    def test_model_refresh_binding_mismatch_stops_before_any_refresh(self):
        client=Client();client.refresh_model=unittest.mock.Mock()
        cfg=config();cfg['freshnessChecks'][0]['datasetId']=R
        with self.assertRaisesRegex(ExportError,'binding'):
            run_exports(cfg,client,Store(),mode='export',refresh_models_before_export=True)
        client.refresh_model.assert_not_called()

    def args(self, **extra):
        return dict(mode='export', freshness_required=True, freshness_retry_enabled=True,
                    freshness_final_fallback_enabled=True, freshness_final_fallback_max_age_days=2,
                    pipeline_run_id=W, retry_now=clock('2026-12-05T13:00:00Z'), **extra)

    def test_only_final_attempt_exports_with_honest_stale_evidence(self):
        store=Store();client=Client('2026-12-03T14:00:00Z')
        for _ in range(3):
            with self.assertRaisesRegex(StaleDataError,'TV_DISPLAY_STALE_RETRYABLE:'):
                run_exports(config(),client,store,**self.args())
        self.assertEqual(client.exports,0)
        result=run_exports(config(),client,store,**self.args())
        self.assertEqual(result['freshnessStatus'],'PublishedWithStaleData')
        manifest=store.jsons[result['manifestPath']]
        for phase in ['beforeExport','beforePublication']:
            self.assertFalse(manifest['freshness'][phase][0]['passed'])
        self.assertEqual(manifest['freshnessValidation']['retryAttempt'],4)
        retry=store.jsons['freshness-retries/'+W+'.json']
        self.assertEqual(retry['status'],'CompletedWithStaleData')
        self.assertEqual(retry['batchId'],result['runId'])

    def test_older_than_two_days_holds_previous_good_batch(self):
        store=Store()
        args=self.args();args['retry_now']=clock('2026-12-05T16:00:00Z')
        with self.assertRaisesRegex(ExportError,'age limit'):
            run_exports(config(),Client('2026-12-02T14:00:00Z'),store,**args)
        self.assertEqual(store.jsons['latest.json']['runId'],'previous-good-run')
        self.assertFalse(store.images)

    def test_queued_retry_can_make_terminal_check_after_cutoff(self):
        store=Store();client=Client('2026-12-04T14:00:00Z')
        with self.assertRaises(StaleDataError):run_exports(config(),client,store,**self.args())
        args=self.args();args['retry_now']=clock('2026-12-05T15:05:00Z')
        result=run_exports(config(),client,store,**args)
        self.assertEqual(store.jsons[result['manifestPath']]['freshnessValidation']['reason'],'RetryCutoff')

    def test_query_or_auth_errors_are_not_stale_fallbacks(self):
        with patch('export_engine.check_freshness',side_effect=ExportError('HTTP 403')):
            with self.assertRaisesRegex(ExportError,'403'):
                run_exports(config(),Client(),Store(),**self.args())

    def test_missing_dates_or_future_dates_cannot_fall_back(self):
        today=NOW.date()
        for evidence in [None,[],[{}],[{'expectedDateCentral':today.isoformat(),'dataDateCentral':(today+timedelta(days=1)).isoformat()}]]:
            with self.subTest(evidence=evidence),self.assertRaises(ExportError):
                validate_stale_dates(evidence,today,2)

    def test_fallback_requires_bounded_retries_and_approved_age(self):
        for changes in [{'freshness_retry_enabled':False},{'freshness_final_fallback_max_age_days':3}]:
            with self.assertRaises(ValueError):run_exports(config(),Client(),Store(),**{**self.args(),**changes})

    def test_exempt_otd_report_is_not_queried_but_binding_is_checked(self):
        cfg=config();cfg['freshnessExemptReports']=[dict(reportWorkspaceId=W,reportId=R2,
            datasetWorkspaceId=W2,datasetId=R2,reason='Only Warehouse dates block TV export')]
        client=Client('2026-12-05T14:00:00Z');client.watermark=unittest.mock.Mock(return_value=client.value)
        result=check_freshness([dict(workspaceId=W,reportId=R),dict(workspaceId=W,reportId=R2)],cfg,client,
                              now=clock('2026-12-05T15:00:00Z'))
        self.assertEqual(len(result),1);self.assertEqual(client.watermark.call_count,1)
        cfg['freshnessExemptReports'][0]['datasetId']=R
        with self.assertRaisesRegex(ExportError,'binding'):
            check_freshness([dict(workspaceId=W,reportId=R),dict(workspaceId=W,reportId=R2)],cfg,client)

    def fallback_fixture(self):
        p,m,c,_=fixture();p.update(FRESHNESS_FINAL_FALLBACK_ENABLED=True)
        v=dict(mode='final_stale_fallback',status='PublishedWithStaleData',maxDataAgeDays=2,
               expectedDateCentral='2026-12-08',pipelineRunId=p['PIPELINE_RUN_ID'],retryAttempt=4,
               cutoffCentral='09:00',delaySeconds=900,decisionAtUtc=NOW.isoformat(),reason='AttemptLimit')
        m['freshnessValidation']=v
        for phase in m['freshness'].values():
            phase[0].update(passed=False,dataDateCentral='2026-12-06')
        retry=dict(status='CompletedWithStaleData',batchId=m['runId'],businessDateCentral='2026-12-08',attempt=4,fallback=copy.deepcopy(v))
        return p,m,c,retry

    def test_delivery_requires_matching_completed_terminal_record(self):
        p,m,c,retry=self.fallback_fixture()
        validate_fresh_batch(m,c,p,NOW,lambda _:retry)
        for change in ['flag','batch','attempt','date','age','record']:
            p,m,c,retry=self.fallback_fixture()
            if change=='flag':p['FRESHNESS_FINAL_FALLBACK_ENABLED']=False
            if change=='batch':retry['batchId']='other'
            if change=='attempt':retry['attempt']=1
            if change=='date':m['freshnessValidation']['expectedDateCentral']='2026-12-07'
            if change=='age':m['freshness']['beforePublication'][0]['dataDateCentral']='2026-12-05'
            if change=='record':retry['status']='Checking'
            with self.subTest(change=change),self.assertRaises(DeliveryError):
                validate_fresh_batch(m,c,p,NOW,lambda _:retry)

    def test_delivery_does_not_accept_early_fallback(self):
        p,m,c,retry=self.fallback_fixture()
        m['freshnessValidation'].update(retryAttempt=1,decisionAtUtc='2026-12-08T14:00:00Z')
        retry.update(attempt=1,fallback=copy.deepcopy(m['freshnessValidation']))
        with self.assertRaises(DeliveryError):validate_fresh_batch(m,c,p,NOW,lambda _:retry)

    def test_fallback_flags_are_typed(self):
        p,_,_,_=self.fallback_fixture();p['FRESHNESS_FINAL_FALLBACK_ENABLED']='false'
        with self.assertRaises(ValueError):validate_parameters(p)

    def test_manual_false_still_verifies_actual_manual_metadata(self):
        self.assertIn('not as_bool(freshness_required)',RUNTIME)
        self.assertIn('Manual recovery: freshness_required=false',RUNTIME)
        self.assertIn('metadata_response.json().get("invokeType") == "Manual"',RUNTIME)
        self.assertEqual(DEFAULTS['freshness_final_fallback_enabled'],'false')


if __name__=='__main__':unittest.main()
