"""Shared SharePoint snapshot and latest names; no I/O or publication side effects."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from snapshot_profiles import validate_embedded_profile


def archive_filename(metadata):
    """Keep legacy URLs for old HTML; use the versioned audience profile for new HTML."""
    batch, digest = metadata.get('batchId'), metadata.get('htmlSha256')
    if (not isinstance(batch, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', batch)
            or not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest)):
        raise ValueError('Archive requires an exact batch and HTML hash')
    profile = validate_embedded_profile(metadata.get('snapshotProfile'),
                                        title=metadata.get('galleryTitle', ''))
    if profile is None or profile['schemaVersion'] == 1:
        return 'power-bi-gallery-' + batch + '-' + digest[:12] + '.html'
    if profile['archiveNaming'] != 'profile-date-time-content':
        raise ValueError('Unsupported archive naming policy')
    stem = profile['displayStem']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,159}', stem):
        raise ValueError('Profile requires a safe filename stem')
    stamp = metadata.get('exportedAtUtc')
    if stamp is None:
        match = re.match(r'^(\d{8}T\d{6}Z)(?:-|$)', batch)
        if not match:
            raise ValueError('Archive requires the snapshot export timestamp')
        stamp = datetime.strptime(match[1], '%Y%m%dT%H%M%SZ').isoformat() + '+00:00'
    try:
        exported = datetime.fromisoformat(stamp.replace('Z', '+00:00'))
        if exported.utcoffset() is None:
            raise ValueError('Missing timezone')
        central = exported.astimezone(ZoneInfo(profile['timezone']))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError('Invalid snapshot export timestamp') from exc
    # Export time distinguishes daily reruns; content distinguishes a new layout or
    # image selection rendered from the very same export, including DST repeats.
    return stem + central.strftime('_%Y-%m-%d_%H%M%S_') + digest[:12] + '.html'


LEGACY_LATEST_FILENAME = 'power-bi-gallery-latest.html'


def latest_filename(metadata):
    """Stable profile bookmark; old/unprofiled snapshots retain the legacy URL."""
    profile = validate_embedded_profile(metadata.get('snapshotProfile'),
                                        title=metadata.get('galleryTitle', ''))
    if profile is None or profile['schemaVersion'] == 1:
        return LEGACY_LATEST_FILENAME
    stem = profile['displayStem']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,159}', stem):
        raise ValueError('Profile requires a safe latest filename stem')
    return stem + '_Latest.html'


def publication_latest_filenames(metadata, compatibility_filename):
    """Keep explicit non-production aliases isolated from the normal bookmarks.

    SHAREPOINT_HTML_FILENAME remains the existing compatibility destination.
    A validation alias produces a second validation-only primary filename.
    """
    if not isinstance(compatibility_filename, str) or not re.fullmatch(
            r'power-bi-gallery-[A-Za-z0-9_-]{1,120}\.html', compatibility_filename):
        raise ValueError('Invalid compatibility/validation HTML filename')
    primary = latest_filename(metadata)
    if compatibility_filename != LEGACY_LATEST_FILENAME:
        primary = compatibility_filename[:-5] + '-profile-Latest.html'
    return primary, compatibility_filename
