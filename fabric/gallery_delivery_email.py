"""Build batch-specific gallery email from a private recipient JSON file.

No network, credential reads, or sending in this module. The caller supplies the
validated original HTML and checks publication before enabling transport.
"""
import base64
import hashlib
import html
import json
import re
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import urlparse, quote

from gallery_attachment import compact_gallery
from gallery_filenames import archive_filename, latest_filename


def attachment_filename(title, metadata):
    """Name the download from the source snapshot, never the send/retry time."""
    stamp = metadata.get('exportedAtUtc')
    if stamp is None:
        match = re.match(r'^(\d{8}T\d{6}Z)(?:-|$)', metadata['batchId'])
        if not match:
            raise ValueError('Attachment requires the snapshot export timestamp')
        stamp = datetime.strptime(match[1], '%Y%m%dT%H%M%SZ').isoformat() + '+00:00'
    try:
        exported = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if exported.utcoffset() is None:
            raise ValueError('Missing timezone')
        central = exported.astimezone(ZoneInfo('America/Chicago'))
    except (TypeError, AttributeError, ValueError) as exc:
        raise ValueError('Invalid snapshot export timestamp') from exc
    slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:160].rstrip('-')
    if not slug:
        raise ValueError('Attachment title requires a readable filename')
    return slug + central.strftime('-%Y-%m-%d-%H%M%S.html')


def recipients(config):
    def normalize(values):
        if not isinstance(values, list) or not 1 <= len(values) <= 50:
            raise ValueError('Supply 1–50 approved work email addresses')
        result = []
        for value in values:
            if not isinstance(value, str) or not re.fullmatch(
                    r'[A-Za-z0-9._+\-]+@vinsonprocess\.com', value.strip(), re.I):
                raise ValueError('Only approved Vinson work addresses are supported')
            result.append(value.strip().lower())
        if len(set(result)) != len(result):
            raise ValueError('Duplicate email recipient')
        return sorted(result)
    actual = normalize(config.get('recipients'))
    if actual != normalize(config.get('approvedRecipients')):
        raise ValueError('Recipients differ from the approved JSON list')
    return actual


def prepare_delivery(payload, metadata, config):
    if type(config.get('enabled', False)) is not bool:
        raise ValueError('Email enabled flag must be a Boolean')
    to = recipients(config)
    batch = metadata['batchId']
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', batch):
        raise ValueError('Invalid gallery batch ID')
    if hashlib.sha256(payload).hexdigest() != metadata['htmlSha256']:
        raise ValueError('Stored gallery hash mismatch')
    mode = config.get('mode', 'both')
    if mode not in ('link', 'attachment', 'both'):
        raise ValueError('Email mode must be link, attachment, or both')
    site = config.get('sitePagesUrl', '').rstrip('/')
    parsed = urlparse(site)
    if (parsed.scheme != 'https' or parsed.hostname != 'vinsonprocess.sharepoint.com'
            or parsed.path != '/sites/DigitalSolutions-MicrsoftFabric2/SitePages'
            or parsed.query or parsed.fragment or parsed.username or parsed.port):
        raise ValueError('Email links must use the approved private Site Pages destination')
    count = int(metadata['imageCount'])
    if not 1 <= count <= 200:
        raise ValueError('Invalid gallery image count')
    title = metadata.get('galleryTitle', 'Power BI Report Snapshots — Operations')
    if (not isinstance(title, str) or not 1 <= len(title.strip()) <= 160
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in title)):
        raise ValueError('Gallery email title must be a short single line')
    title = title.strip()
    from snapshot_profiles import validate_embedded_profile
    profile = validate_embedded_profile(metadata.get('snapshotProfile'), title=title)
    compact, evidence = compact_gallery(payload, expected_count=count, max_base64_bytes=25_000_000)
    filename = archive_filename(metadata)
    attachment_name = attachment_filename(title, metadata)
    archive = site + '/' + quote(filename)
    latest = site + '/' + quote(latest_filename(metadata))
    body = '<p>Hi,</p><p><strong>' + html.escape(title) + '</strong></p><p>Your report snapshots are ready.</p>'
    if mode in ('link', 'both'):
        body += '<p><a href="' + html.escape(archive, quote=True) + '">View the snapshot from this email</a><br>This link keeps the specific report snapshot sent in this email.</p>'
        body += '<p><a href="' + html.escape(latest, quote=True) + '">View the latest published gallery</a><br>Bookmark this link for future updates. Reopen or refresh it after a newer gallery is published.</p>'
        body += '<p>Both online links require approved SharePoint access. They may show the same images when this email is sent.</p>'
    if mode in ('attachment', 'both'):
        body += '<p><strong>View offline:</strong> The attached HTML contains all ' + str(count) + ' report images. Save the attachment and open it in a browser on your computer. Local viewing needs no SharePoint access, Power BI sign-in, or internet connection. This saved copy does not update automatically.</p>'
        if mode == 'both':
            body += '<p>Downloading a file from SharePoint still requires access first; saving the email attachment does not use SharePoint.</p>'
    body += '<p>Batch: ' + html.escape(batch) + '. These are static report snapshots, not interactive Power BI reports.</p>'
    envelope = dict(personalizations=[dict(to=[dict(email=email)]) for email in to],
        subject=title,
        content=[dict(type='text/html', value=body)],
        **{'from': dict(email='FabricAlerts@vinsonprocess.com', name='Vinson Reports')})
    if mode in ('attachment', 'both'):
        envelope['attachments'] = [dict(filename=attachment_name, type='text/html',
            disposition='attachment', content=base64.b64encode(compact).decode('ascii'))]
    if len(json.dumps(envelope).encode()) > int(config.get('maxMessageBytes', 20_000_000)):
        raise ValueError('Gallery email exceeds the configured message budget')
    body_sha256 = hashlib.sha256(body.encode()).hexdigest()
    key = hashlib.sha256(json.dumps(dict(batchId=batch, htmlSha256=evidence['compactHtmlSha256'],
        recipients=to, mode=mode, archiveUrl=archive,
        attachmentFilename=attachment_name if mode in ('attachment', 'both') else None,
        emailBodySha256=body_sha256), sort_keys=True).encode()).hexdigest()
    return compact, envelope, dict(deliveryKey=key, batchId=batch,
        attachmentSha256=evidence['compactHtmlSha256'], attachmentBytes=len(compact),
        attachmentFilename=attachment_name,
        emailBodySha256=body_sha256,
        recipientCount=len(to), recipients=to, imageCount=count, galleryTitle=title,
        snapshotProfile=profile, mode=mode,
        archiveUrl=archive, latestUrl=latest, compression=evidence)
