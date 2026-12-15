"""Snapshot-based download names preserve publication URLs and retry safety."""
import hashlib
import unittest

from gallery_delivery_email import attachment_filename, prepare_delivery
from test_gallery_mail_sender import synthetic_gallery


class AttachmentNameTests(unittest.TestCase):
    def test_central_time_including_summer_daylight_saving(self):
        title = 'Power BI Report Snapshots — Operations'
        for stamp, expected in (
            ('2026-12-14T15:16:30Z', '2026-12-14-091630'),
            ('2026-07-14T15:16:30Z', '2026-07-14-101630'),
            ('2026-12-15T01:16:30Z', '2026-12-14-191630'),
        ):
            self.assertEqual(attachment_filename(title, dict(exportedAtUtc=stamp)),
                             'power-bi-report-snapshots-operations-' + expected + '.html')

    def test_missing_or_naive_timestamp_fails_closed(self):
        for metadata in (dict(batchId='unknown'), dict(exportedAtUtc='2026-12-14T09:00:00')):
            with self.assertRaises(ValueError):
                attachment_filename('Operations', metadata)

    def test_download_name_does_not_rename_sharepoint_or_change_html(self):
        payload, _ = synthetic_gallery()
        meta = dict(batchId='20261214T151630Z-test', imageCount=6,
                    htmlSha256=hashlib.sha256(payload).hexdigest())
        config = dict(enabled=True, mode='both', recipients=['owner@vinsonprocess.com'],
                      approvedRecipients=['owner@vinsonprocess.com'],
                      sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')
        compact, body, evidence = prepare_delivery(payload, meta, config)
        self.assertEqual(body['attachments'][0]['filename'],
                         'power-bi-report-snapshots-operations-2026-12-14-091630.html')
        self.assertTrue(evidence['archiveUrl'].endswith(
            'power-bi-gallery-' + meta['batchId'] + '-' + meta['htmlSha256'][:12] + '.html'))
        self.assertTrue(evidence['latestUrl'].endswith('/power-bi-gallery-latest.html'))
        self.assertEqual(evidence['deliveryKey'], prepare_delivery(payload, meta, config)[2]['deliveryKey'])
        self.assertEqual(evidence['attachmentSha256'], hashlib.sha256(compact).hexdigest())


if __name__ == '__main__':
    unittest.main()
