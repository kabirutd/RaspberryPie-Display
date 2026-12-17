"""Regression coverage for manual dialog and notebook JSON conversion failures."""
import copy
import json
import unittest

from gallery_manifest_pipeline import normalize_selection_parameter, SELECTION_EXPRESSION
from sharepoint_gallery import parse_image_selection, prepare
from test_sharepoint_gallery import Store


class GalleryParameterTests(unittest.TestCase):
    def test_all_images_across_null_representations(self):
        for value in (None, 'null', ' null ', '"null"'):
            with self.subTest(value=value):
                self.assertIsNone(parse_image_selection(value))
                _, result = prepare(Store(), batch_id='batch-test', source_environment='prod',
                                    image_names=parse_image_selection(value))
                self.assertEqual(result['imageCount'], 6)

    def test_array_and_quoted_array_preserve_subset_and_order(self):
        value = ['report-2.png', 'report-1.png']
        for representation in (value, json.dumps(value), json.dumps(json.dumps(value))):
            self.assertEqual(parse_image_selection(representation), value)

    def test_invalid_selection_never_becomes_all_images(self):
        for value in ('', ' ', 'invalid', '{}', {}, [], '[]', True, 2,
                      '[null]', '["same.png","SAME.png"]', '[""]',
                      json.dumps(json.dumps('null')), ['a.png'] * 201):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    parse_image_selection(value)

    def test_pipeline_patch_is_narrow_idempotent_and_preserves_defaults(self):
        old = dict(properties=dict(parameters=dict(GALLERY_IMAGES_JSON=dict(type='String', defaultValue='null')),
            activities=[dict(name='Prepare_Or_Stage_Gallery', typeProperties=dict(parameters=dict(
                GALLERY_IMAGES_JSON=dict(type='string', value=dict(type='Expression', value='@pipeline().parameters.GALLERY_IMAGES_JSON'))))),
                dict(name='Keep_Other_Activity', typeProperties=dict(example=True))]))
        original = copy.deepcopy(old)
        fixed = normalize_selection_parameter(old)
        self.assertEqual(old, original)
        self.assertEqual(fixed, normalize_selection_parameter(fixed))
        self.assertEqual(fixed['properties']['parameters'], old['properties']['parameters'])
        self.assertEqual(fixed['properties']['activities'][1], old['properties']['activities'][1])
        parameter = fixed['properties']['activities'][0]['typeProperties']['parameters']['GALLERY_IMAGES_JSON']
        self.assertEqual(parameter, dict(type='string', value=dict(type='Expression', value=SELECTION_EXPRESSION)))


if __name__ == '__main__':
    unittest.main()
