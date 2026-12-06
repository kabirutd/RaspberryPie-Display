import copy
import traceback
import unittest
from unittest.mock import patch

from export_engine import ExportError, StaleDataError, MorningRetry, STALE_RETRY_MARKER, run_exports, check_freshness
from test_freshness import Client, config, clock
from test_export_engine import FakeStore, W
from build_bundle import DEFAULTS, pipeline


class Store(FakeStore):
    def read_optional(self, key):
        return copy.deepcopy(self.jsons.get(key))


class RetryTests(unittest.TestCase):
    def retry(self, store, at='2026-12-05T13:10:00Z', **kwargs):
        return MorningRetry(store, W, now=clock(at), **kwargs)

    def test_three_more_attempts_then_terminal(self):
        store = Store()
        for attempt in range(1, 5):
            retry = self.retry(store)
            self.assertEqual(retry.record['attempt'], attempt)
            with self.assertRaises(ExportError) as error:
                retry.stale(StaleDataError('old'))
            self.assertEqual(STALE_RETRY_MARKER in str(error.exception), attempt < 4)
        with self.assertRaises(ExportError): self.retry(store)
        self.assertFalse(store.images)
        self.assertEqual(store.jsons['latest.json']['runId'], 'previous-good-run')

    def test_no_next_attempt_at_or_after_cutoff(self):
        for at in ['2026-12-05T14:45:00Z', '2026-12-05T15:00:00Z', '2026-12-06T01:00:00Z']:
            with self.subTest(at=at):
                retry = self.retry(Store(), at)
                with self.assertRaises(ExportError) as error: retry.stale(StaleDataError('old'))
                self.assertNotIn(STALE_RETRY_MARKER, str(error.exception))

    def test_queued_retry_blocks_at_cutoff_or_next_day(self):
        for at in ['2026-12-05T15:00:00Z', '2026-12-06T13:00:00Z']:
            store = Store()
            with self.assertRaises(StaleDataError): self.retry(store).stale(StaleDataError('old'))
            with self.assertRaises(ExportError): self.retry(store, at)

    def test_summer_cutoff_uses_cdt(self):
        retry = self.retry(Store(), '2026-07-05T13:45:00Z')
        with self.assertRaises(ExportError) as error: retry.stale(StaleDataError('old'))
        self.assertNotIn(STALE_RETRY_MARKER, str(error.exception))

    def test_stale_then_fresh_exports_once(self):
        store, client = Store(), Client()
        args = dict(mode='export', freshness_required=True, freshness_retry_enabled=True,
                    pipeline_run_id=W, retry_now=clock('2026-12-05T13:00:00Z'))
        with patch('export_engine.check_freshness', side_effect=StaleDataError('old')):
            with self.assertRaisesRegex(StaleDataError, STALE_RETRY_MARKER):
                run_exports(config(), client, store, **args)
        self.assertEqual(client.exports, 0)
        with patch('export_engine.check_freshness', return_value=[{'passed':True}]):
            result = run_exports(config(), client, store, **args)
        self.assertEqual(client.exports, 2)
        self.assertEqual(store.jsons['freshness-retries/'+W+'.json']['status'], 'Completed')
        with self.assertRaises(ExportError): run_exports(config(), client, store, **args)
        self.assertEqual(client.exports, 2)
        self.assertEqual(store.jsons['latest.json']['runId'], result['runId'])

    def test_other_errors_and_post_render_stale_never_match(self):
        for error, sequence in [(ExportError('auth failed'), None),
                                (StaleDataError('late change'), [[{'passed':True}], StaleDataError('late change')])]:
            store = Store()
            with patch('export_engine.check_freshness', side_effect=sequence or error):
                try:
                    run_exports(config(), Client(), store, mode='export', freshness_required=True,
                        freshness_retry_enabled=True, pipeline_run_id=W,
                        retry_now=clock('2026-12-05T13:00:00Z'))
                except ExportError:
                    self.assertNotIn(STALE_RETRY_MARKER, traceback.format_exc())
                else: self.fail('Expected rejection')
            with self.assertRaises(ExportError): self.retry(store)
            self.assertEqual(store.jsons['latest.json']['runId'], 'previous-good-run')

    def test_settings_fail_closed_and_policy_matches(self):
        for kwargs in [{'cutoff':'9am'}, {'delay_seconds':0}]:
            with self.assertRaises(ValueError): self.retry(Store(), **kwargs)
        policy = pipeline(DEFAULTS)['properties']['activities'][0]['policy']
        self.assertEqual(policy['retry'], 3)
        self.assertEqual(policy['retryIntervalInSeconds'], int(DEFAULTS['freshness_retry_delay_seconds']))
        self.assertIn('.Error.Message', policy['retryConditions']['value'])
        self.assertIn(STALE_RETRY_MARKER, policy['retryConditions']['value'])

    def test_future_business_date_is_not_a_retryable_stale_error(self):
        data = config()
        data['freshnessChecks'][0]['valueKind'] = 'business_date'
        with self.assertRaises(ExportError) as error:
            check_freshness([{'workspaceId':data['freshnessChecks'][0]['reportWorkspaceId'],
                              'reportId':data['freshnessChecks'][0]['reportId']}],
                data, Client('2026-12-06'), now=clock('2026-12-05T13:00:00Z'))
        self.assertNotIsInstance(error.exception, StaleDataError)


if __name__ == '__main__': unittest.main()
