"""The email and HTML use the same configurable snapshot title."""
import hashlib
import json
import re
import unittest
from image_gallery import render_gallery
from gallery_delivery_email import prepare_delivery
from test_gallery_mail_sender import synthetic_gallery
from gallery_release import daily_email_profile
import test_gallery_daily_email as email_tests


class GalleryTitleTests(unittest.TestCase):
    def setUp(self):
        self.payload,self.png=synthetic_gallery()
        self.manifest=dict(runId='batch',exportedAtUtc='2026-12-14T14:00:00Z',freshness={})
        self.images=[dict(imageName='one.png',payload=self.png)]
        self.config=dict(enabled=True,mode='both',recipients=['owner@vinsonprocess.com'],
            approvedRecipients=['owner@vinsonprocess.com'],sitePagesUrl='https://vinsonprocess.sharepoint.com/sites/DigitalSolutions-MicrsoftFabric2/SitePages')

    def test_page_title_heading_and_email_subject_match_each_division(self):
        for division in ('Operations','Finance','Sales','Marketing'):
            title='Power BI Report Snapshots — '+division
            page=render_gallery(self.manifest,self.images,gallery_title=title)
            data=json.loads(re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>',page,re.S).group(1))
            self.assertEqual(data['galleryTitle'],title)
            self.assertIn('<title>'+title+'</title>',page)
            self.assertIn('<h1>'+title+'</h1>',page)
            payload=page.encode();meta=dict(batchId='batch',exportedAtUtc=data['generated'],htmlSha256=hashlib.sha256(payload).hexdigest(),imageCount=1,galleryTitle=data['galleryTitle'])
            _,body,evidence=prepare_delivery(payload,meta,self.config)
            self.assertEqual(body['subject'],title)
            self.assertEqual(evidence['galleryTitle'],title)

    def test_title_is_escaped_without_recursive_placeholder_expansion(self):
        title='Finance <x> & __DATA__ </script>'
        page=render_gallery(self.manifest,self.images,gallery_title=title)
        self.assertIn('<title>Finance &lt;x&gt; &amp; __DATA__ &lt;/script&gt;</title>',page)
        data=json.loads(re.search(r'<script id="gallery-data" type="application/json">(.*?)</script>',page,re.S).group(1))
        self.assertEqual(data['galleryTitle'],title)

    def test_empty_multiline_and_oversized_titles_are_rejected(self):
        for title in ('','bad\nBcc: unexpected','x'*161):
            with self.assertRaises(ValueError):render_gallery(self.manifest,self.images,gallery_title=title)
            with self.assertRaises(ValueError):prepare_delivery(self.payload,dict(batchId='batch',htmlSha256=hashlib.sha256(self.payload).hexdigest(),imageCount=6,galleryTitle=title),self.config)

    def test_release_preserves_the_configured_division_title(self):
        source=email_tests.fixture();source['properties']['parameters']['GALLERY_TITLE']=dict(type='String',defaultValue='Power BI Report Snapshots — Finance')
        mapped=daily_email_profile(source,environment='prod',notebook_id='prod-gallery',cleanup_notebook_id='prod-cleanup',carousel_folder_path='Approved library',sender_notebook_id='prod-sender',secret_activity=email_tests.key_activity())
        self.assertEqual(mapped['properties']['parameters']['GALLERY_TITLE']['defaultValue'],'Power BI Report Snapshots — Finance')
        self.assertEqual(mapped['properties']['activities'][0]['typeProperties']['parameters']['GALLERY_TITLE']['value']['value'],'@pipeline().parameters.GALLERY_TITLE')


if __name__=='__main__':unittest.main()
