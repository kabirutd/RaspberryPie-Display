import unittest

from export_engine import ExportError, check_freshness
from test_freshness import Client, clock, config
from test_export_engine import W, R


class MultipleWatermarkTests(unittest.TestCase):
    def test_all_report_sources_must_be_current(self):
        data = config()
        data['freshnessChecks'][0]['watermarks'] = [
            {'name':'SAP','query':'EVALUATE ROW("DataAsOf",1)'},
            {'name':'EPS','query':'EVALUATE ROW("DataAsOf",2)'}]
        client = Client()
        client.watermark = lambda ws, model, query, column: (
            '2026-12-05T12:00:00Z' if query.endswith('1)') else '2026-12-04T12:00:00Z')
        with self.assertRaises(ExportError):
            check_freshness([{'workspaceId':W,'reportId':R}],data,client,
                            now=clock('2026-12-05T13:00:00Z'))
        client.watermark = lambda *args:'2026-12-05T12:00:00Z'
        evidence = check_freshness([{'workspaceId':W,'reportId':R}],data,client,
                                  now=clock('2026-12-05T13:00:00Z'))
        self.assertEqual([e['checkName'] for e in evidence],['SAP','EPS'])
        self.assertTrue(all(e['passed'] for e in evidence))

    def test_malformed_or_duplicate_watermarks_fail(self):
        for watermarks in [[],[None],[{'name':'x','query':'EVALUATE ROW("DataAsOf",1)'}]*2]:
            data = config()
            data['freshnessChecks'][0]['watermarks'] = watermarks
            with self.assertRaises(ValueError):
                check_freshness([{'workspaceId':W,'reportId':R}],data,Client())


if __name__=='__main__': unittest.main()
