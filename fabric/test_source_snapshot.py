import copy
import unittest
from export_engine import ExportError, StaleDataError, check_freshness, publish_batch
from test_freshness import Client, clock, config
from test_export_engine import W, R, W2, R2, FakeStore

BASE=f'abfss://{W}@onelake.dfs.fabric.microsoft.com/{R}/Files/source'
NOW=clock('2026-12-07T23:00:00Z')


class SourceSnapshotTests(unittest.TestCase):
    def fixture(self):
        data=config()
        rule=data['freshnessChecks'][0]
        rule.update(name='EPS',sourceSnapshot={
            'sourceReceiptPath':BASE+'/source.json','publicationReceiptPath':BASE+'/published.json',
            'expectedSheetIds':[1,2,3],'modelSheetIds':[1],
            'modelSnapshotQuery':'EVALUATE model_snapshot'})
        sheets=[{'sheet_id':s,'version':10+s} for s in [1,2,3]]
        receipts={BASE+'/source.json':{'checked_at_utc':'2026-12-07T08:55:00Z',
            'status':'PASS','target_mode':'canonical','action':'run','sheets':copy.deepcopy(sheets)},
            BASE+'/published.json':{'checked_at_utc':'2026-12-06T09:06:00Z',
            'status':'PASS','batch_id':R2,'sheets':copy.deepcopy(sheets)}}
        client=Client('2026-12-06T08:56:00Z')
        client.query_rows=lambda *args:[{'[SheetId]':1,'[Version]':11,'[BatchId]':R2}]
        return data,receipts,client

    def check(self,data,receipts,client,now=NOW,reader=None):
        return check_freshness([{'workspaceId':W,'reportId':R}],data,client,now=now,
            read_json=reader or (lambda p:copy.deepcopy(receipts[p])))

    def test_unchanged_data_keeps_real_load_date_and_records_current_source_proof(self):
        data,receipts,client=self.fixture()
        e=self.check(data,receipts,client)[0]
        self.assertTrue(e['passed'])
        self.assertEqual(e['dataDateCentral'],'2026-12-06')
        self.assertEqual(e['expectedDateCentral'],'2026-12-07')
        self.assertEqual(e['freshnessBasis'],'verified_source_snapshot')
        self.assertTrue(e['sourceVerification']['passed'])

    def test_old_source_check_and_new_central_day_block_even_with_current_model_date(self):
        data,receipts,client=self.fixture()
        for when in ['2026-12-08T06:01:00Z','2026-12-08T13:00:00Z']:
            with self.subTest(when=when),self.assertRaises(StaleDataError):
                self.check(data,receipts,client,now=clock(when))
        receipts[BASE+'/source.json']['checked_at_utc']='2026-12-06T08:55:00Z'
        client.value='2026-12-07T12:00:00Z'
        with self.assertRaises(StaleDataError):self.check(data,receipts,client)

    def test_changed_unpublished_source_and_mismatched_model_block(self):
        data,receipts,client=self.fixture()
        receipts[BASE+'/source.json']['sheets'][0]['version']=12
        with self.assertRaisesRegex(StaleDataError,'Changed source is not yet published'):
            self.check(data,receipts,client)
        receipts[BASE+'/published.json']['sheets'][0]['version']=12
        with self.assertRaisesRegex(StaleDataError,'Model batch/version differs'):
            self.check(data,receipts,client)
        client.query_rows=lambda *a:[{'[SheetId]':1,'[Version]':12,'[BatchId]':R2}]
        self.assertTrue(self.check(data,receipts,client)[0]['passed'])

    def test_wrong_model_batch_or_extra_scope_blocks(self):
        for row in [{'[SheetId]':1,'[Version]':11,'[BatchId]':R},
                    {'[SheetId]':2,'[Version]':12,'[BatchId]':R2}]:
            data,receipts,client=self.fixture()
            client.query_rows=lambda *a:[row]
            with self.assertRaises(StaleDataError):self.check(data,receipts,client)

    def test_failed_source_or_publication_blocks(self):
        for key in ['source','published']:
            data,receipts,client=self.fixture()
            receipts[BASE+'/'+key+'.json']['status']='FAIL'
            with self.assertRaises(StaleDataError):self.check(data,receipts,client)

    def test_incomplete_duplicate_malformed_and_future_receipts_fail_closed(self):
        for change in ['scope','duplicate','version','future','naive']:
            data,receipts,client=self.fixture();r=receipts[BASE+'/source.json']
            if change=='scope':r['sheets'].pop()
            elif change=='duplicate':r['sheets'][1]=r['sheets'][0]
            elif change=='version':r['sheets'][0]['version']='11'
            elif change=='future':r['checked_at_utc']='2026-12-08T08:55:00Z'
            else:r['checked_at_utc']='2026-12-07T08:55:00'
            with self.subTest(change=change),self.assertRaises(ExportError):self.check(data,receipts,client)

    def test_receipt_change_during_query_blocks(self):
        data,receipts,client=self.fixture();reads=[]
        def reader(path):
            value=copy.deepcopy(receipts[path]);reads.append(path)
            if len(reads)>2 and path.endswith('source.json'):value['sheets'][0]['version']=12
            return value
        with self.assertRaisesRegex(StaleDataError,'changed during'):
            self.check(data,receipts,client,reader=reader)

    def test_no_receipt_reader_or_unsafe_path_is_rejected(self):
        data,receipts,client=self.fixture()
        with self.assertRaises(ExportError):
            check_freshness([{'workspaceId':W,'reportId':R}],data,client,now=NOW)
        data['freshnessChecks'][0]['sourceSnapshot']['sourceReceiptPath']='https://example.com/source.json'
        with self.assertRaises(ValueError):self.check(data,receipts,client)

    def test_other_stale_watermarks_are_not_relaxed(self):
        data,receipts,client=self.fixture();rule=data['freshnessChecks'][0]
        rule['watermarks']=[copy.deepcopy(rule),{'name':'SAP','query':'EVALUATE sap'}]
        with self.assertRaisesRegex(StaleDataError,'SAP=2026-12-06'):
            self.check(data,receipts,client)

    def test_changed_proof_during_render_preserves_last_good_pointer(self):
        data,receipts,client=self.fixture()
        before=self.check(data,receipts,client)
        after=copy.deepcopy(before);after[0]['sourceVerification']['publicationBatchId']=R
        from export_engine import normalize_requirements,resolve_pages
        rows=resolve_pages(normalize_requirements(data),client);store=FakeStore()
        with self.assertRaisesRegex(ExportError,'changed during export'):
            publish_batch(rows,client,store,freshness=before,before_publish=lambda:after)
        self.assertEqual(store.jsons['latest.json']['runId'],'previous-good-run')
        self.assertFalse(store.images)


if __name__=='__main__':unittest.main()
