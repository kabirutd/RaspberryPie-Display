import copy
import hashlib
import json
import re
import unittest

from snapshot_profiles import OPERATIONS_LW_TX, LEGACY_OPERATIONS_LW_TX, validate_profile, profile_path
from gallery_filenames import archive_filename
from image_gallery import render_gallery
from gallery_delivery_email import prepare_delivery
from test_gallery_mail_sender import synthetic_gallery


class SnapshotProfileTests(unittest.TestCase):
    def test_deployment_mapping_preserves_targets_and_schedules(self):
        from gallery_release import STORAGE, operations_lw_tx_profile
        for env in ('dev', 'prod'):
            storage = STORAGE[env]
            values = dict(ENVIRONMENT=env, OUTPUT_WORKSPACE_ID=storage['workspaceId'],
                          OUTPUT_LAKEHOUSE_ID=storage['lakehouseId'], OUTPUT_FILES_PATH=storage['filesPath'],
                          GALLERY_TITLE='legacy', SHAREPOINT_HTML_FILENAME='power-bi-gallery-latest.html')
            original = dict(properties=dict(parameters={k: dict(defaultValue=v) for k,v in values.items()},
                activities=[dict(name='Prepare_Or_Stage_Gallery', typeProperties=dict(parameters={})),
                            dict(name='Existing_Copy', target='unchanged')]), schedules=['preserve'])
            mapped = operations_lw_tx_profile(original, environment=env)
            self.assertEqual(mapped['schedules'], original['schedules'])
            self.assertEqual(mapped['properties']['activities'][1], original['properties']['activities'][1])
            self.assertEqual(mapped['properties']['parameters']['SHAREPOINT_HTML_FILENAME'],
                             original['properties']['parameters']['SHAREPOINT_HTML_FILENAME'])
            self.assertNotIn('SNAPSHOT_PROFILE_PATH', original['properties']['parameters'])
            with self.assertRaises(ValueError):
                operations_lw_tx_profile(original, environment='prod' if env=='dev' else 'dev')

    def test_environment_mapping_and_tampering(self):
        for env in ('dev', 'prod'):
            profile = dict(OPERATIONS_LW_TX, environment=env)
            self.assertEqual(validate_profile(profile, environment=env), profile)
            self.assertIn('gallery-automation-'+env+'/config/profiles/', profile_path(env))
            for patch in ({'environment': 'other'}, {'profileId': '../finance'},
                          {'displayStem': 'Finance'}, {'businessUnit': 'PMG'},
                          {'recoveryMinimumDays': 0}, {'credential': 'not-allowed'}):
                with self.assertRaises(ValueError):
                    validate_profile(dict(profile, **patch), environment=env)

    def test_title_profile_attachment_and_preserved_links(self):
        _, png = synthetic_gallery()
        title = OPERATIONS_LW_TX['displayStem']
        manifest = dict(runId='20261215T141530Z-test', exportedAtUtc='2026-12-15T14:15:30Z',
                        snapshotProfile=copy.deepcopy(OPERATIONS_LW_TX), freshness={})
        payload = render_gallery(manifest, [dict(imageName='one.png', payload=png)],
                                 gallery_title=title).encode()
        data = json.loads(re.search(rb'<script id="gallery-data" type="application/json">(.*?)</script>', payload, re.S).group(1))
        self.assertEqual(data['snapshotProfile'], OPERATIONS_LW_TX)
        config = dict(enabled=False, mode='both', recipients=['owner@vinsonprocess.com'],
                      approvedRecipients=['owner@vinsonprocess.com'],
                      sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')
        metadata = dict(batchId=manifest['runId'], exportedAtUtc=data['generated'],
                        htmlSha256=hashlib.sha256(payload).hexdigest(), imageCount=1,
                        galleryTitle=title, snapshotProfile=data['snapshotProfile'])
        _, envelope, evidence = prepare_delivery(payload, metadata, config)
        self.assertEqual(envelope['subject'], title)
        self.assertEqual(evidence['attachmentFilename'],
                         'powerbi-report-snapshots-operations-lw-tx-2026-12-15-081530.html')
        self.assertEqual(evidence['archiveUrl'].split('/')[-1], archive_filename(metadata))
        self.assertTrue(evidence['archiveUrl'].split('/')[-1].startswith(title + '_2026-12-15_081530_'))
        self.assertTrue(evidence['latestUrl'].endswith('/' + OPERATIONS_LW_TX['displayStem'] + '_Latest.html'))
        with self.assertRaises(ValueError):
            prepare_delivery(payload, dict(metadata, galleryTitle='Finance'), config)
        self.assertIn('FC Service includes all plants', data['snapshotProfile']['scope'])


if __name__ == '__main__':
    unittest.main()
