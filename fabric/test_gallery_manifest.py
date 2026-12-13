"""Manifest variation and loop contracts; no network or credentials."""
import copy
import json
import unittest
from test_sharepoint_gallery import Store
from sharepoint_gallery import prepare
from gallery_attachment import compact_gallery
from gallery_manifest_pipeline import manifest_pipeline


class ManifestTests(unittest.TestCase):
    def test_add_and_remove_and_reorder(self):
        store = Store()
        extra = dict(store.manifest['images'][-1], imageName='extra.png', order=7,
                     relativePath='runs/batch-test/images/extra.png')
        store.manifest['images'].append(extra)
        for names, count in ((None, 7), (['extra.png', 'report-0.png'], 2)):
            page, metadata = prepare(store, batch_id='batch-test', source_environment='prod',
                                     expected_count=0, image_names=names)
            self.assertEqual(metadata['imageCount'], count)
            compact, evidence = compact_gallery(page, expected_count=count)
            self.assertEqual(len(evidence['images']), count)
            self.assertEqual(compact.count(b'data:image/webp;base64,'), count)

    def test_invalid_selection_and_incomplete_batch(self):
        for names in ([], ['missing.png'], ['report-0.png', 'REPORT-0.png']):
            with self.assertRaises(ValueError):
                prepare(Store(), batch_id='batch-test', source_environment='prod', expected_count=0, image_names=names)

    def test_loop_rewires_both_endpoints_and_success_dependency(self):
        location = dict(fileName='fixed.png', folderPath='test')
        endpoint = dict(datasetSettings=dict(typeProperties=dict(location=location)))
        pl = dict(properties=dict(parameters=dict(EXPECTED_IMAGE_COUNT=dict(defaultValue=6)), activities=[
            dict(name='Prepare_Or_Stage_Gallery', type='TridentNotebook', typeProperties=dict(parameters={})),
            dict(name='Upload_Carousel_Image_1', type='Copy', typeProperties=dict(source=copy.deepcopy(endpoint), sink=copy.deepcopy(endpoint))),
            dict(name='Upload_Lossless_HTML_Archive', type='Copy', dependsOn=[dict(activity='Upload_Carousel_Image_1', dependencyConditions=['Succeeded'])])]))
        saved = copy.deepcopy(pl)
        result = manifest_pipeline(pl)
        self.assertEqual(pl, saved)
        loop = result['properties']['activities'][1]
        self.assertEqual(loop['type'], 'ForEach')
        for side in ('source', 'sink'):
            self.assertEqual(loop['typeProperties']['activities'][0]['typeProperties'][side]['datasetSettings']['typeProperties']['location']['fileName']['value'], '@item().name')
        self.assertEqual(result['properties']['activities'][-1]['dependsOn'][0]['activity'], loop['name'])


if __name__ == '__main__':
    unittest.main()
