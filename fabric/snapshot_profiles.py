"""Validated snapshot audience profiles; no credentials, I/O, or access grants."""
import copy


LEGACY_OPERATIONS_LW_TX = {
    'schemaVersion': 1,
    'profileId': 'operations-lw-tx',
    'department': 'operations',
    'location': {'code': 'lw', 'state': 'TX', 'plantId': '0020'},
    'businessUnit': None,
    'displayStem': 'PowerBI-Report-Snapshots-Operations-LW-TX',
    'timezone': 'America/Chicago',
    'scope': 'Lewisville audience; FC Service includes all plants; EPS unchanged',
    'linksMode': 'preserve-operations',
    'recoveryMinimumDays': 30,
}

# Version 1 stays readable when an older, already-published HTML file is replayed.
OPERATIONS_LW_TX = dict(copy.deepcopy(LEGACY_OPERATIONS_LW_TX),
                        schemaVersion=2, archiveNaming='profile-date-time-content')


def validate_profile(profile, *, environment):
    """Phase-one compatibility profile. New targets require explicit review."""
    if environment not in ('dev', 'prod') or not isinstance(profile, dict):
        raise ValueError('Explicit snapshot profile environment required')
    expected = [dict(p, environment=environment)
                for p in (LEGACY_OPERATIONS_LW_TX, OPERATIONS_LW_TX)]
    if profile not in expected:
        raise ValueError('Snapshot profile differs from the approved Operations-LW-TX contract')
    return copy.deepcopy(profile)


def profile_path(environment):
    if environment not in ('dev', 'prod'):
        raise ValueError('Unknown snapshot environment')
    return f'Files/TV-Display/gallery-automation-{environment}/config/profiles/operations-lw-tx.json'


def public_profile(profile):
    result = copy.deepcopy(profile)
    result.pop('environment', None)
    return validate_embedded_profile(result, title=result.get('displayStem'))


def validate_embedded_profile(profile, *, title):
    if profile is None:
        return None  # Existing archived HTML remains usable.
    if (profile not in (LEGACY_OPERATIONS_LW_TX, OPERATIONS_LW_TX)
            or title != profile['displayStem']):
        raise ValueError('Embedded snapshot profile/title mismatch')
    return copy.deepcopy(profile)
