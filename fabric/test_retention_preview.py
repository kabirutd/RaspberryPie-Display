import unittest
from datetime import datetime, timezone
from retention_preview import preview_retention


class Store:
    def list_runs(self):return ['latest','old','pending','active','recent','../config']
    def read_json(self,path):
        if path=='latest.json':return {'runId':'latest'}
        run=path.split('/')[1]
        if run=='pending':raise FileNotFoundError()
        if path.endswith('_SUCCESS.json'):return {'runId':run,'status':'Succeeded'}
        return {'runId':run,'status':'Succeeded','exportedAtUtc':'2026-12-07T12:00:00Z' if run=='recent' else '2026-10-01T12:00:00Z'}


class Tests(unittest.TestCase):
    def test_only_completed_unprotected_old_batch_is_candidate(self):
        p=preview_retention(Store(),protected_run_ids=['active'],now=datetime(2026,12,8,18,tzinfo=timezone.utc))
        self.assertEqual([r['runId'] for r in p['candidates']],['old'])
        self.assertFalse(p['deletionEnabled'])
    def test_missing_latest_fails_closed(self):
        class NoLatest(Store):
            def read_json(self,path):return {}
        with self.assertRaises(ValueError):preview_retention(NoLatest())
    def test_invalid_retention_rejected(self):
        for days in [0,-1,True,'30']:
            with self.assertRaises(ValueError):preview_retention(Store(),retention_days=days)


if __name__=='__main__':unittest.main()
