import copy
import unittest
from gallery_release import STORAGE, daily_profile, validate_daily_profile
from gallery_manifest_pipeline import manifest_pipeline


def fixture():
    names = ['Prepare_Or_Stage_Gallery'] + [f'Upload_Carousel_Image_{n}' for n in range(1, 7)]
    names += ['Upload_Lossless_HTML_Archive', 'Upload_Lossless_HTML_Latest', 'Optional_Gallery_Email']
    generate = dict(name=names[0], type='TridentNotebook', typeProperties={})
    copies = [dict(name=name, type='Copy', typeProperties=dict(source=dict(datasetSettings=dict(
        connectionSettings=dict(properties=dict(typeProperties=dict(workspaceId='dev', artifactId='dev')))))))
        for name in names[1:-1]]
    return dict(properties=dict(parameters={}, activities=[generate, *copies,
        dict(name=names[-1], type='IfCondition', typeProperties={})]))


class GalleryReleaseTests(unittest.TestCase):
    def test_dynamic_profile_maps_the_nested_copy_and_rejects_dev_reference(self):
        source = fixture()
        source['properties']['parameters']['EXPECTED_IMAGE_COUNT'] = dict(type='Int', defaultValue=6)
        source['properties']['activities'][0]['typeProperties']['parameters'] = {}
        for action in source['properties']['activities'][1:-1]:
            action['typeProperties']['source']['datasetSettings']['typeProperties'] = dict(location=dict(fileName='prototype.png'))
            action['typeProperties']['sink'] = dict(datasetSettings=dict(typeProperties=dict(location=dict(fileName='prototype.png'))))
        result = daily_profile(manifest_pipeline(source), environment='prod', notebook_id='prod-notebook')
        self.assertEqual(len(result['properties']['activities']), 4)
        self.assertTrue(validate_daily_profile(result, environment='prod', notebook_id='prod-notebook'))
        nested = result['properties']['activities'][1]['typeProperties']['activities'][0]
        nested['typeProperties']['source']['datasetSettings']['connectionSettings']['properties']['typeProperties']['workspaceId'] = STORAGE['dev']['workspaceId']
        with self.assertRaises(ValueError):
            validate_daily_profile(result, environment='prod', notebook_id='prod-notebook')

    def test_production_maps_all_storage_and_removes_email(self):
        source = fixture()
        saved = copy.deepcopy(source)
        result = daily_profile(source, environment='prod', notebook_id='production-notebook')
        self.assertEqual(source, saved)
        self.assertEqual(len(result['properties']['activities']), 9)
        self.assertTrue(validate_daily_profile(result, environment='prod', notebook_id='production-notebook'))
        defaults = result['properties']['parameters']
        self.assertFalse(defaults['EMAIL_PREPARE_PREVIEW']['defaultValue'])
        self.assertEqual(defaults['BATCH_ID']['defaultValue'], '')
        self.assertTrue(defaults['RESOLVE_LATEST_BATCH']['defaultValue'])
        self.assertEqual(defaults['SOURCE_WAIT_SECONDS']['defaultValue'], 600)

    def test_production_rejects_dev_copy_storage(self):
        result = daily_profile(fixture(), environment='prod', notebook_id='production-notebook')
        action = result['properties']['activities'][1]
        action['typeProperties']['source']['datasetSettings']['connectionSettings']['properties']['typeProperties']['workspaceId'] = STORAGE['dev']['workspaceId']
        with self.assertRaises(ValueError):
            validate_daily_profile(result, environment='prod', notebook_id='production-notebook')

    def test_rejects_pinned_daily_batch_and_send_enabled(self):
        for key, value in [('BATCH_ID', 'yesterday'), ('SEND_EMAIL_TEST', True)]:
            result = daily_profile(fixture(), environment='prod', notebook_id='production-notebook')
            result['properties']['parameters'][key]['defaultValue'] = value
            with self.assertRaises(ValueError):
                validate_daily_profile(result, environment='prod', notebook_id='production-notebook')

    def test_rejects_unknown_activity_contract_or_environment(self):
        source = fixture()
        source['properties']['activities'].pop()
        with self.assertRaises(ValueError):
            daily_profile(source, environment='prod', notebook_id='production-notebook')
        with self.assertRaises(ValueError):
            daily_profile(fixture(), environment='unknown', notebook_id='notebook')


if __name__ == '__main__':
    unittest.main()
