"""Manual overrides must be explicit, audited, run-bound, and never scheduled."""
import unittest
from unittest.mock import patch

from export_engine import ExportError, StaleDataError, run_exports
from test_export_engine import FakeClient, FakeStore, W
from test_freshness import config, clock
from test_morning_retries import Store
from test_pisignage_deploy import fixture, NOW
from pisignage_deploy import DeliveryError, validate_fresh_batch, validate_parameters
from build_bundle import DEFAULTS, RUNTIME, pipeline


class OverrideTests(unittest.TestCase):
    def args(self):
        return dict(mode='export', pipeline_run_id=W, freshness_required=True,
                    freshness_retry_enabled=True, freshness_override=True,
                    freshness_override_reason='Manual recovery after CRM completion',
                    manual_run_verified=True)

    def test_explicit_override_exports_without_queries_or_retries(self):
        store = FakeStore()
        with patch('export_engine.check_freshness', side_effect=AssertionError('must not query')):
            result = run_exports(config(), FakeClient(), store, **self.args())
        manifest = store.jsons[result['manifestPath']]
        self.assertEqual(len(manifest['images']), 2)
        self.assertNotIn('freshness', manifest)
        self.assertEqual(manifest['freshnessValidation']['status'], 'SkippedByExplicitOverride')
        self.assertEqual(manifest['freshnessValidation']['pipelineRunId'], W)
        self.assertFalse(any(k.startswith('freshness-retries/') for k in store.jsons))

    def test_scheduled_or_unverified_override_rejected_before_export(self):
        args = self.args(); args['manual_run_verified'] = False
        client = FakeClient()
        with self.assertRaisesRegex(ValueError, 'verified manual'):
            run_exports(config(), client, FakeStore(), **args)
        self.assertEqual(client.exports, 0)

    def test_override_requires_reason_and_run_id(self):
        for changes in [{'freshness_override_reason': ''}, {'pipeline_run_id': ''},
                        {'freshness_override_reason': 'x' * 501}]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                run_exports(config(), FakeClient(), FakeStore(), **{**self.args(), **changes})

    def test_legacy_false_cannot_silently_bypass_pipeline(self):
        with self.assertRaisesRegex(ValueError, 'explicit manual'):
            run_exports(config(), FakeClient(), FakeStore(), mode='export',
                        pipeline_run_id=W, freshness_required='False')

    def test_case_insensitive_false_keeps_freshness_guard(self):
        for flag in [False, 'false', 'False', 'FALSE']:
            with self.subTest(flag=flag), patch('export_engine.check_freshness', side_effect=StaleDataError('stale')):
                with self.assertRaises(StaleDataError):
                    run_exports(config(), FakeClient(), FakeStore(), mode='export',
                                pipeline_run_id=W, freshness_required=True, freshness_override=flag)

    def test_fresh_manual_after_cutoff_still_exports(self):
        store = Store()
        with patch('export_engine.check_freshness', return_value=[{'passed': True}]):
            result = run_exports(config(), FakeClient(), store, mode='export',
                pipeline_run_id=W, freshness_required=True, freshness_retry_enabled=True,
                retry_now=clock('2026-12-05T16:00:00Z'))
        self.assertEqual(len(store.jsons[result['manifestPath']]['images']), 2)

    def override_fixture(self):
        p, m, c, _ = fixture()
        p.update(FRESHNESS_OVERRIDE=True, FRESHNESS_OVERRIDE_REASON='Recovery')
        m.pop('freshness')
        m['freshnessValidation'] = dict(mode='manual_override', status='SkippedByExplicitOverride',
            reason='Recovery', manualRunVerified=True, pipelineRunId='job', expectedDateCentral='2026-12-08')
        return p, m, c

    def test_delivery_accepts_matching_override_but_not_legacy_missing_proof(self):
        p, m, c = self.override_fixture()
        validate_fresh_batch(m, c, p, NOW)
        m.pop('freshnessValidation')
        with self.assertRaises(DeliveryError): validate_fresh_batch(m, c, p, NOW)

    def test_delivery_rejects_cross_run_incomplete_or_unrequested_bypass(self):
        for change in ['run', 'reason', 'date', 'unverified', 'flag', 'images']:
            p, m, c = self.override_fixture()
            if change == 'run': m['pipelineRunId'] = 'other'
            if change == 'reason': p['FRESHNESS_OVERRIDE_REASON'] = 'different'
            if change == 'date': m['freshnessValidation']['expectedDateCentral'] = '2026-12-07'
            if change == 'unverified': m['freshnessValidation']['manualRunVerified'] = False
            if change == 'flag': p['FRESHNESS_OVERRIDE'] = False
            if change == 'images': m['images'] = []
            with self.subTest(change=change), self.assertRaises(DeliveryError):
                validate_fresh_batch(m, c, p, NOW)

    def test_override_delivery_flag_is_typed(self):
        p, _, _ = self.override_fixture(); p['FRESHNESS_OVERRIDE'] = 'false'
        with self.assertRaises(ValueError): validate_parameters(p)

    def test_override_does_not_bypass_report_mapping(self):
        p, m, c = self.override_fixture()
        c['images'][0]['reportId'] = 'expected-report'
        with self.assertRaisesRegex(DeliveryError, 'mapping'):
            validate_fresh_batch(m, c, p, NOW)

    def test_defaults_and_actual_invocation_lookup(self):
        self.assertEqual(DEFAULTS['freshness_override'], 'false')
        self.assertIn('metadata_response.json().get("invokeType") == "Manual"', RUNTIME)
        params = pipeline(DEFAULTS)['properties']['activities'][0]['typeProperties']['parameters']
        self.assertEqual(params['pipeline_id']['value']['value'], '@pipeline().Pipeline')


if __name__ == '__main__': unittest.main()
