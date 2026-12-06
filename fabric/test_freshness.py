import copy
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from export_engine import ExportError, PowerBIClient, check_freshness, run_exports
from test_export_engine import W, R, W2, R2, FakeClient, FakeStore, Session, Response, requirements
from build_bundle import DEFAULTS, pipeline


class Client(FakeClient):
    def __init__(self, value='2026-12-05T11:52:29'):
        super().__init__()
        self.value = value
    def report(self, *args):
        return {'datasetId': R2, 'datasetWorkspaceId': W2}
    def watermark(self, *args):
        return self.value


def config():
    data = requirements()
    data['requireUpstreamSuccess'] = False
    data['freshnessChecks'] = [{'reportWorkspaceId': W, 'reportId': R,
        'datasetWorkspaceId': W2, 'datasetId': R2,
        'query': 'EVALUATE ROW("DataAsOf", MAX(Fact[LoadedUTC]))'}]
    return data


def clock(value):
    return lambda: datetime.fromisoformat(value.replace('Z', '+00:00'))


class FreshnessTests(unittest.TestCase):
    def check(self, value, when, data=None):
        return check_freshness([{'workspaceId':W, 'reportId':R}], data or config(),
                               Client(value), now=clock(when))

    def test_current_data_passes_and_records_central_offset(self):
        e = self.check('2026-12-05T11:52:29', '2026-12-06T01:00:00Z')[0]
        self.assertEqual(e['dataDateCentral'], '2026-12-05')
        self.assertTrue(e['dataAsOfCentral'].endswith('-06:00'))

    def test_utc_tomorrow_is_still_today_central(self):
        self.assertTrue(self.check('2026-12-06T00:15:00Z', '2026-12-06T01:00:00Z')[0]['passed'])

    def test_utc_today_before_central_midnight_is_yesterday(self):
        with self.assertRaises(ExportError):
            self.check('2026-12-05T02:00:00Z', '2026-12-05T13:00:00Z')

    def test_dst_uses_cdt_in_summer(self):
        e = self.check('2026-07-05T05:01:00Z', '2026-07-05T12:00:00Z')[0]
        self.assertTrue(e['dataAsOfCentral'].endswith('-05:00'))

    def test_dst_transition_and_central_midnight(self):
        self.assertTrue(self.check('2026-11-01T06:30:00Z', '2026-11-01T07:30:00Z')[0]['passed'])
        with self.assertRaises(ExportError):
            self.check('2026-12-06T05:59:59Z', '2026-12-06T06:00:01Z')

    def test_blank_malformed_and_future_fail_closed(self):
        for value in [None, '', 'not-a-date', '2026-12-07T12:00:00Z']:
            with self.subTest(value=value), self.assertRaises(ExportError):
                self.check(value, '2026-12-06T01:00:00Z')

    def test_missing_rules_binding_changes_and_uncovered_reports_block(self):
        for change in ['missing', 'binding', 'coverage']:
            data = config()
            if change == 'missing': data.pop('freshnessChecks')
            elif change == 'binding': data['freshnessChecks'][0]['datasetId'] = R
            else: data['freshnessChecks'][0]['reportId'] = R2
            with self.assertRaises(ExportError):
                self.check('2026-12-05T11:00:00Z','2026-12-05T13:00:00Z',data)

    def test_stale_data_blocks_before_any_export_or_storage_write(self):
        client, store = Client('2026-12-04T12:00:00Z'), FakeStore()
        with self.assertRaises(ExportError):
            run_exports(config(), client, store, mode='export', freshness_required=True)
        self.assertEqual(client.exports, 0)
        self.assertEqual(store.images, {})
        self.assertEqual(store.jsons, {'latest.json': {'runId': 'previous-good-run'}})

    def test_api_error_inside_success_response_rejected(self):
        for body in [{'results':[{'error':{'code':'BadQuery'}}]},
                     {'results':[{'tables':[{'rows':[], 'error':{'code':'Truncated'}}]}]},
                     {'results':[{'tables':[{'rows':[{'[DataAsOf]':'2026-12-05','[Other]':1}]}]}]}]:
            with self.assertRaises(ExportError):
                PowerBIClient(lambda:'fake',Session(Response(data=body))).watermark(W,R,'EVALUATE ROW("DataAsOf",1)')

    def test_wait_can_observe_later_publication(self):
        client = Client()
        values = iter(['2026-12-04T12:00:00Z','2026-12-05T12:00:00Z'])
        client.watermark = lambda *args: next(values)
        ticks = iter([0,0,0,1])
        e = check_freshness([{'workspaceId':W,'reportId':R}], config(), client,
            now=clock('2026-12-05T13:00:00Z'), wait_seconds=10,
            sleep=lambda _:None, clock=lambda:next(ticks))
        self.assertTrue(e[0]['passed'])

    def test_prepublication_check_failure_keeps_last_good_images(self):
        client, store = Client(), FakeStore()
        with patch('export_engine.check_freshness', side_effect=[[{'passed':True}],ExportError('midnight')]):
            with self.assertRaises(ExportError):
                run_exports(config(), client, store, mode='export', freshness_required=True)
        self.assertEqual(client.exports, 2)
        self.assertFalse(store.images)
        self.assertEqual(store.jsons['latest.json']['runId'],'previous-good-run')

    def test_current_export_records_both_checks_and_keeps_individual_images(self):
        client, store = Client(), FakeStore()
        evidence = [{'passed':True,'expectedDateCentral':'2026-12-05','timeZone':'America/Chicago'}]
        with patch('export_engine.check_freshness', return_value=evidence) as check:
            result = run_exports(config(),client,store,mode='export',freshness_required=True)
        self.assertEqual(check.call_count,2)
        self.assertEqual(client.exports,2)
        manifest=store.jsons[result['manifestPath']]
        self.assertEqual(manifest['freshness']['beforeExport'],evidence)
        self.assertEqual(manifest['freshness']['beforePublication'],evidence)

    def test_freshness_only_mode_never_exports_or_writes(self):
        client, store = Client(),FakeStore()
        with patch('export_engine.check_freshness',return_value=[{'passed':True}]):
            result=run_exports(config(),client,store,mode='freshness')
        self.assertEqual(result['status'],'FreshnessVerified')
        self.assertEqual(client.exports,0)
        self.assertEqual(store.jsons,{'latest.json':{'runId':'previous-good-run'}})

    def test_changed_watermark_during_render_holds_batch(self):
        client,store=Client(),FakeStore()
        first=[{'reportId':R,'dataAsOfCentral':'2026-12-05T06:00:00-06:00'}]
        second=[{'reportId':R,'dataAsOfCentral':'2026-12-05T07:00:00-06:00'}]
        with patch('export_engine.check_freshness',side_effect=[first,second]):
            with self.assertRaisesRegex(ExportError,'changed during export'):
                run_exports(config(),client,store,mode='export',freshness_required=True)
        self.assertFalse(store.images)
        self.assertEqual(store.jsons['latest.json']['runId'],'previous-good-run')

    def test_pipeline_maps_freshness_parameters(self):
        p = pipeline(DEFAULTS)['properties']
        self.assertEqual(p['parameters']['freshness_required']['defaultValue'],'true')
        self.assertEqual(p['parameters']['freshness_timezone']['defaultValue'],'America/Chicago')
        self.assertIn('freshness_required',p['activities'][0]['typeProperties']['parameters'])


if __name__ == '__main__': unittest.main()
