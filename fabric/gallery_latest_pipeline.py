"""Publish a profile latest bookmark and its existing compatibility alias.

No new connections, destinations, schedules, credentials, or deletions.
"""
import copy

PRIMARY = 'Upload_Lossless_HTML_Latest'
COMPATIBILITY = 'Upload_Lossless_HTML_Legacy_Latest'
LEGACY_FIELD = "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).losslessLegacyLatestFilename"


def with_latest_compatibility(pipeline):
    result = copy.deepcopy(pipeline)
    actions = result['properties']['activities']
    primary = [a for a in actions if a['name'] == PRIMARY]
    if len(primary) != 1 or primary[0]['type'] != 'Copy':
        raise ValueError('Expected exactly one tested primary HTML Copy')
    old = [a for a in actions if a['name'] == COMPATIBILITY]
    alias = copy.deepcopy(primary[0])
    alias['name'] = COMPATIBILITY
    alias['dependsOn'] = [dict(activity=PRIMARY, dependencyConditions=['Succeeded'])]
    alias['typeProperties']['sink']['datasetSettings']['typeProperties']['location']['fileName'] = dict(
        type='Expression', value=LEGACY_FIELD)
    if old:
        if len(old) != 1 or old[0] != alias:
            raise ValueError('Existing latest compatibility step differs from the reviewed Copy')
        if actions.index(old[0]) != actions.index(primary[0]) + 1:
            raise ValueError('Compatibility Copy must follow the primary Copy')
        if any(d['activity'] == PRIMARY for a in actions if a['name'] != COMPATIBILITY for d in a.get('dependsOn', [])):
            raise ValueError('Downstream publication steps must wait for compatibility Copy')
        return result
    for action in actions:
        for dependency in action.get('dependsOn', []):
            if dependency['activity'] == PRIMARY:
                dependency['activity'] = COMPATIBILITY
    actions.insert(actions.index(primary[0]) + 1, alias)
    return result
