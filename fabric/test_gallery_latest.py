"""Profile latest naming, retained bookmarks, and the publication success boundary."""
import copy
import unittest

from gallery_filenames import latest_filename, publication_latest_filenames, archive_filename
from gallery_latest_pipeline import with_latest_compatibility, PRIMARY, COMPATIBILITY
from snapshot_profiles import OPERATIONS_LW_TX, LEGACY_OPERATIONS_LW_TX
from gallery_delivery_email import prepare_delivery
from sharepoint_gallery import prepare
from test_sharepoint_gallery import Store


def fixture():
    primary = dict(name=PRIMARY, type='Copy', dependsOn=[dict(activity='Archive', dependencyConditions=['Succeeded'])],
        policy=dict(secureInput=True, secureOutput=True), typeProperties=dict(
            source=dict(datasetSettings=dict(typeProperties=dict(location=dict(fileName='index.html',folderPath='verified-html')))),
            sink=dict(datasetSettings=dict(typeProperties=dict(location=dict(folderPath='SitePages',fileName=dict(type='Expression',value='profile-name'))),externalReferences=dict(connection='existing-connection')))))
    return dict(properties=dict(parameters=dict(example=dict(defaultValue='preserve')),activities=[
        dict(name='Archive',type='Copy'),primary,dict(name='Cleanup',type='TridentNotebook',dependsOn=[dict(activity=PRIMARY,dependencyConditions=['Succeeded'])])]))


class LatestTests(unittest.TestCase):
    def meta(self, profile=OPERATIONS_LW_TX):
        return dict(snapshotProfile=copy.deepcopy(profile),galleryTitle=OPERATIONS_LW_TX['displayStem'])

    def test_profile_latest_is_stable_and_legacy_profiles_keep_old_url(self):
        self.assertEqual(latest_filename(self.meta()),OPERATIONS_LW_TX['displayStem']+'_Latest.html')
        for profile in (None,LEGACY_OPERATIONS_LW_TX):
            self.assertEqual(latest_filename(self.meta(profile)), 'power-bi-gallery-latest.html')
        with self.assertRaises(ValueError):
            latest_filename(self.meta(dict(OPERATIONS_LW_TX,displayStem='../other')))

    def test_primary_and_compatibility_names_and_isolated_validation(self):
        self.assertEqual(publication_latest_filenames(self.meta(),'power-bi-gallery-latest.html'),
            (OPERATIONS_LW_TX['displayStem']+'_Latest.html','power-bi-gallery-latest.html'))
        self.assertEqual(publication_latest_filenames(self.meta(),'power-bi-gallery-validation.html'),
            ('power-bi-gallery-validation-profile-Latest.html','power-bi-gallery-validation.html'))
        for name in ('../other.html','other.json',None):
            with self.assertRaises(ValueError):publication_latest_filenames(self.meta(),name)

    def test_copy_uses_identical_source_and_requires_both_before_cleanup(self):
        original=fixture();old=copy.deepcopy(original);new=with_latest_compatibility(original)
        self.assertEqual(original,old);self.assertEqual(with_latest_compatibility(new),new)
        primary,alias=new['properties']['activities'][1:3]
        self.assertEqual(primary['typeProperties']['source'],alias['typeProperties']['source'])
        self.assertEqual(primary['policy'],alias['policy'])
        self.assertEqual(primary['typeProperties']['sink']['datasetSettings']['externalReferences'],alias['typeProperties']['sink']['datasetSettings']['externalReferences'])
        self.assertEqual(alias['dependsOn'],[dict(activity=PRIMARY,dependencyConditions=['Succeeded'])])
        self.assertEqual(new['properties']['activities'][3]['dependsOn'][0]['activity'],COMPATIBILITY)
        self.assertEqual(new['properties']['parameters'],original['properties']['parameters'])

    def test_tampered_existing_alias_or_bypassed_success_dependency_is_rejected(self):
        for mode in ('destination','dependency'):
            changed=with_latest_compatibility(fixture())
            if mode=='destination':changed['properties']['activities'][2]['typeProperties']['sink']['datasetSettings']['externalReferences']['connection']='other'
            else:changed['properties']['activities'][3]['dependsOn'][0]['activity']=PRIMARY
            with self.assertRaises(ValueError):with_latest_compatibility(changed)

    def test_email_uses_profile_latest_without_changing_snapshot_or_attachment(self):
        page,meta=prepare(Store(),batch_id='batch-test',source_environment='prod',gallery_title=OPERATIONS_LW_TX['displayStem'],snapshot_profile=copy.deepcopy(OPERATIONS_LW_TX))
        config=dict(enabled=False,mode='both',recipients=['owner@vinsonprocess.com'],approvedRecipients=['owner@vinsonprocess.com'],sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')
        _,body,evidence=prepare_delivery(page,meta,config)
        self.assertEqual(evidence['latestUrl'],config['sitePagesUrl']+'/'+publication_latest_filenames(meta,'power-bi-gallery-latest.html')[0])
        self.assertIn(evidence['latestUrl'],body['content'][0]['value'])
        self.assertEqual(evidence['archiveUrl'].rsplit('/',1)[1],archive_filename(meta))
        self.assertEqual(evidence['attachmentFilename'],'powerbi-report-snapshots-operations-lw-tx-2026-01-01-203000.html')

    def test_native_cleanup_and_email_promotion_preserve_compatibility_boundary(self):
        import test_gallery_carousel_cleanup as fixtures
        import test_gallery_daily_email as mail_fixtures
        from gallery_cleanup_pipeline import with_carousel_cleanup
        from gallery_release import daily_email_profile, validate_daily_email_profile
        source=with_latest_compatibility(fixtures.CarouselCleanupTests().pipeline_fixture())
        source=with_carousel_cleanup(source,workspace_id='dev',notebook_id='cleanup')
        self.assertEqual(source['properties']['activities'][5]['dependsOn'][0]['activity'],COMPATIBILITY)
        args=dict(environment='prod',notebook_id='prod-gallery',cleanup_notebook_id='prod-cleanup',carousel_folder_path='Approved library',sender_notebook_id='prod-sender',secret_activity=mail_fixtures.key_activity())
        result=daily_email_profile(source,**args,email_enabled=False)
        self.assertTrue(validate_daily_email_profile(result,**{k:v for k,v in args.items() if k!='carousel_folder_path'}))
        self.assertEqual(result['properties']['activities'][5]['dependsOn'][0]['activity'],COMPATIBILITY)
        self.assertFalse(result['properties']['parameters']['SEND_GALLERY_EMAIL']['defaultValue'])
