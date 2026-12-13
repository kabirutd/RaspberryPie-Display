"""Read gallery bytes inside a sender notebook, rather than pipeline parameters.

The API key is supplied at run time by a secured activity. It is never returned,
written to a checkpoint, or included in an exception message.
"""
import base64
import hashlib
import json
from gallery_attachment import compact_gallery
from gallery_sendgrid import attachment_plan


def prepare_sender(payload, metadata, config, *, approved_recipient):
    if hashlib.sha256(payload).hexdigest() != metadata['htmlSha256']:
        raise ValueError('Stored gallery hash mismatch')
    compact, evidence = compact_gallery(payload, expected_count=metadata['imageCount'])
    compact_meta = dict(metadata, htmlSha256=evidence['compactHtmlSha256'])
    compact_meta['filename'] = metadata['filename'].replace(
        metadata['htmlSha256'][:12], compact_meta['htmlSha256'][:12])
    plan = attachment_plan(compact, compact_meta, config, approved_recipient=approved_recipient)
    body = dict(personalizations=[dict(to=[dict(email=approved_recipient)])],
                subject=plan['Subject'], content=[dict(type='text/html', value=plan['HtmlBody'])],
                attachments=[dict(type='text/html', disposition='attachment',
                    filename=plan['AttachmentName'], content=plan['AttachmentBase64'])],
                **{'from': dict(email='FabricAlerts@vinsonprocess.com', name='Vinson Fabric Pipeline Alerts')})
    key = hashlib.sha256(json.dumps(dict(batchId=metadata['batchId'],
        htmlSha256=compact_meta['htmlSha256'], to=approved_recipient,
        galleryUrl=config.get('galleryUrl')), sort_keys=True).encode()).hexdigest()
    return compact, body, dict(deliveryKey=key, batchId=metadata['batchId'],
        sourceHtmlSha256=metadata['htmlSha256'], attachmentSha256=compact_meta['htmlSha256'],
        attachmentBytes=len(compact), imageCount=metadata['imageCount'], compression=evidence)


def submit_sender(body, api_key, *, enabled=False, session=None):
    if enabled is not True:
        return dict(status='NoSendValidated', sent=False)
    if not isinstance(api_key, str) or not api_key:
        raise ValueError('Approved run-time mail credential is missing')
    if session is None:
        import requests
        session = requests.Session()
    try:
        response = session.post('https://api.sendgrid.com/v3/mail/send', json=body,
            headers={'Authorization': 'Bearer ' + api_key}, timeout=60, allow_redirects=False)
    except Exception:
        raise RuntimeError('Mail submission outcome uncertain; inspect checkpoint before retrying') from None
    if response.status_code != 202:
        raise RuntimeError('Mail provider did not accept the message (HTTP ' + str(response.status_code) + ')')
    return dict(status='ProviderAccepted', sent=True)
