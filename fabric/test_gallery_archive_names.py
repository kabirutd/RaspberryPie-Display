"""Archive compatibility, Central dates, collisions, and publisher/email agreement."""
import copy
import hashlib
import unittest

from gallery_filenames import archive_filename
from gallery_delivery_email import prepare_delivery
from sharepoint_gallery import prepare
from snapshot_profiles import (OPERATIONS_LW_TX, LEGACY_OPERATIONS_LW_TX,
                               validate_profile, public_profile)
from test_sharepoint_gallery import Store


class ArchiveNameTests(unittest.TestCase):
    def metadata(self, **changes):
        return dict(dict(batchId='20261216T135000Z-test',
                         exportedAtUtc='2026-12-16T13:50:00Z',
                         htmlSha256='a' * 64, galleryTitle=OPERATIONS_LW_TX['displayStem'],
                         snapshotProfile=copy.deepcopy(OPERATIONS_LW_TX)), **changes)

    def test_export_time_uses_chicago_date_and_daylight_saving(self):
        for stamp, local in [('2026-12-16T13:50:00Z', '2026-12-16_075000'),
                             ('2026-07-16T13:50:00Z', '2026-07-16_085000'),
                             ('2026-12-16T02:30:00Z', '2026-12-15_203000')]:
            self.assertEqual(archive_filename(self.metadata(exportedAtUtc=stamp)),
                             OPERATIONS_LW_TX['displayStem'] + '_' + local + '_' + 'a' * 12 + '.html')

    def test_retries_are_stable_and_changed_content_gets_another_name(self):
        first = self.metadata()
        self.assertEqual(archive_filename(first), archive_filename(copy.deepcopy(first)))
        self.assertNotEqual(archive_filename(first), archive_filename(self.metadata(htmlSha256='b' * 64)))
        self.assertNotEqual(archive_filename(first), archive_filename(self.metadata(exportedAtUtc='2026-12-16T14:50:00Z')))

    def test_repeated_dst_hour_uses_content_id_to_keep_both_snapshots(self):
        first = self.metadata(exportedAtUtc='2026-11-01T06:30:00Z')
        second = self.metadata(exportedAtUtc='2026-11-01T07:30:00Z', htmlSha256='b' * 64)
        self.assertIn('_2026-11-01_013000_', archive_filename(first))
        self.assertIn('_2026-11-01_013000_', archive_filename(second))
        self.assertNotEqual(archive_filename(first), archive_filename(second))

    def test_legacy_profiles_and_unprofiled_archives_keep_their_urls(self):
        expected = 'power-bi-gallery-20261216T135000Z-test-' + 'a' * 12 + '.html'
        for profile in (None, copy.deepcopy(LEGACY_OPERATIONS_LW_TX)):
            self.assertEqual(archive_filename(self.metadata(snapshotProfile=profile)), expected)
        for env in ('dev', 'prod'):
            old = dict(LEGACY_OPERATIONS_LW_TX, environment=env)
            self.assertEqual(public_profile(validate_profile(old, environment=env)), LEGACY_OPERATIONS_LW_TX)

    def test_invalid_references_fail_before_publication(self):
        for patch in (dict(htmlSha256='wrong'), dict(batchId='../other'),
                      dict(exportedAtUtc='2026-12-16T08:00:00'), dict(exportedAtUtc='invalid'),
                      dict(snapshotProfile=dict(OPERATIONS_LW_TX, archiveNaming='overwrite-daily'))):
            with self.assertRaises(ValueError):
                archive_filename(self.metadata(**patch))

    def test_publisher_and_email_use_one_name_while_latest_and_attachment_stay_stable(self):
        page, meta = prepare(Store(), batch_id='batch-test', source_environment='prod',
                             snapshot_profile=copy.deepcopy(OPERATIONS_LW_TX),
                             gallery_title=OPERATIONS_LW_TX['displayStem'])
        config = dict(enabled=False, mode='both', recipients=['owner@vinsonprocess.com'],
                      approvedRecipients=['owner@vinsonprocess.com'],
                      sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')
        _, _, evidence = prepare_delivery(page, meta, config)
        self.assertEqual(meta['filename'], archive_filename(meta))
        self.assertEqual(evidence['archiveUrl'].rsplit('/', 1)[1], meta['filename'])
        self.assertEqual(evidence['latestUrl'], config['sitePagesUrl'] + '/' + OPERATIONS_LW_TX['displayStem'] + '_Latest.html')
        self.assertEqual(evidence['attachmentFilename'],
                         'powerbi-report-snapshots-operations-lw-tx-2026-01-01-203000.html')


if __name__ == '__main__':
    unittest.main()
