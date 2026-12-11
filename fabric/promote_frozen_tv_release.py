"""Promote the privately frozen, accepted TV release from a prepared Fabric cell.

This is explicit release tooling, never a scheduled notebook dependency. The
calling cell supplies FabricAPI, OneLake read/save helpers, and reviewed IDs.
Existing production credentials, schedules, models and SQL items are not changed.
Run only after the actual dev pipeline acceptance has been frozen in OneLake.
"""
import copy
import json

from production_migration import digest, notebook_parameters, set_notebook_parameters, promote_config
from pisignage_promotion import ALLOWED_MAPPING, code_hash, validate_production_mapping
from release_promotion import release_hashes, pipeline_definition
from build_pisignage_deploy import definition as nb_definition


def promote_frozen_tv_release(context):
    names = ('api', 'read_uri', 'save', 'get_nb', 'get_pipe', 'schedules',
             'DEV', 'PROD', 'DEV_LH', 'PROD_LH', 'DEV_PL', 'PROD_PL',
             'DEV_EX', 'PROD_EX', 'DEV_DN', 'PROD_DN', 'DEVROOT',
             'PRODROOT', 'RELEASE', 'PROD_RELEASE')
    missing = [key for key in names if key not in context]
    if missing:
        raise RuntimeError('Prepared release context is missing: ' + ', '.join(missing))
    api, read, save, nb, pipe, schedules = [context[k] for k in names[:6]]
    ids = {k: context[k] for k in names[6:]}
    dev, prod = ids['DEV'], ids['PROD']
    release, target = ids['RELEASE'], ids['PROD_RELEASE']
    frozen = read(release + '/dev.frozen.json')
    assert frozen['devScheduleDisabled'] is True
    assert set(frozen['acceptance']) == {'normal', 'manual', 'fallback'}
    assert all(c['allSixPngHashesVerified'] for c in frozen['acceptance'].values())
    assert release_hashes(nb(dev, ids['DEV_EX']), pipe(dev, ids['DEV_PL']),
                          read(ids['DEVROOT'] + '/config/reports.test.json')) == frozen['hashes']
    assert code_hash(nb(dev, ids['DEV_DN'])) == frozen['deliveryCodeHash']
    old = read(release + '/prod.before.json')
    oldp = notebook_parameters(old['deliveryNotebook'])
    oldex = notebook_parameters(old['exportNotebook'])
    for key, item in [('exportNotebook', ids['PROD_EX']), ('deliveryNotebook', ids['PROD_DN'])]:
        actual = nb(prod, item)
        assert code_hash(actual) == code_hash(old[key]), 'Production code drift'
        assert notebook_parameters(actual) == notebook_parameters(old[key]), 'Production parameter drift'
    assert digest(pipe(prod, ids['PROD_PL'])) == digest(old['pipeline']), 'Production pipeline drift'
    assert digest(read(ids['PRODROOT'] + '/config/reports.prod.json')) == digest(old['config']), 'Production config drift'
    dev_schedules = schedules(dev, ids['DEV_PL'])
    assert dev_schedules == read(release + '/dev.before.json')['schedules']
    assert schedules(prod, ids['PROD_PL']) == old['schedules']

    old_images = {r['imageName']: r for r in old['config']['images']}
    assert len(old_images) == 6 and set(old_images) == {r['imageName'] for r in frozen['config']['images']}
    report_map = {r['reportId']: old_images[r['imageName']]['reportId'] for r in frozen['config']['images']}
    assert len(report_map) == 2
    cfg = promote_config(frozen['config'], prod, report_map)
    env_keys = {'environment', 'config_workspace_id', 'config_lakehouse_id', 'config_files_path',
                'output_workspace_id', 'output_lakehouse_id', 'output_files_path'}
    for key in ('auth_mode', 'tenant_id', 'client_id', 'key_vault_url', 'client_secret_name'):
        assert notebook_parameters(frozen['exportNotebook']).get(key) == oldex.get(key), 'Authentication mapping requires separate review'
    ex = set_notebook_parameters(frozen['exportNotebook'], {k: oldex[k] for k in env_keys})
    dn = set_notebook_parameters(frozen['deliveryNotebook'],
                                {**{k: oldp[k] for k in ALLOWED_MAPPING},
                                 'RUN_ID': '', 'PIPELINE_RUN_ID': '', 'DRY_RUN': True})
    # Retain the target's existing bindings; this release grants no credential access.
    ex['metadata'] = copy.deepcopy(old['exportNotebook']['metadata'])
    dn['metadata'] = copy.deepcopy(old['deliveryNotebook']['metadata'])
    pl = copy.deepcopy(frozen['pipeline'])
    defaults = pl['properties']['parameters']
    olddefaults = {k: v.get('defaultValue') for k, v in old['pipeline']['properties']['parameters'].items()}
    mapped = env_keys | {'source_workspace_override', 'report_overrides_json', 'auth_mode',
                         'tenant_id', 'client_id', 'key_vault_url', 'client_secret_name'}
    mapped |= {k for k in olddefaults if k.startswith(('pisignage_', 'failure_'))}
    for key in mapped:
        if key in defaults:
            defaults[key]['defaultValue'] = olddefaults[key]
    daily = {'freshness_required': 'true', 'freshness_retry_enabled': 'true',
             'freshness_override': False, 'freshness_override_reason': '',
             'freshness_final_fallback_enabled': True, 'freshness_final_fallback_max_age_days': 2,
             'refresh_models_before_export': 'true', 'stale_notice_enabled': True,
             'pisignage_dry_run': False, 'mode': 'export'}
    for key, value in daily.items():
        defaults[key]['defaultValue'] = value
    for value in defaults.values():
        if value['type'].lower() == 'string' and isinstance(value.get('defaultValue'), (list, dict)):
            value['defaultValue'] = json.dumps(value['defaultValue'])
    old_activities = {a['name']: a for a in old['pipeline']['properties']['activities']}
    email = old_activities['Export_Failed_Watchdog']['typeProperties']['pipelineId']

    def map_activities(activities):
        for a in activities:
            tp = a.get('typeProperties', {})
            if a['type'] == 'TridentNotebook':
                previous = old_activities[a['name']]
                for key, value in previous['typeProperties'].items():
                    if key not in {'notebookId', 'workspaceId', 'parameters'}:
                        tp[key] = copy.deepcopy(value)
                if 'externalReferences' in previous:
                    a['externalReferences'] = copy.deepcopy(previous['externalReferences'])
                tp.update(workspaceId=prod, notebookId=ids['PROD_DN'] if a['name'] == 'NB_PiSignage_Deploy' else ids['PROD_EX'])
            if a['type'] == 'InvokePipeline':
                tp.update(workspaceId=prod, pipelineId=email)
            for key in ('ifTrueActivities', 'ifFalseActivities'):
                map_activities(tp.get(key, []))
    map_activities(pl['properties']['activities'])
    pl = json.loads(json.dumps(pl).replace(dev, prod))
    mapping = {'workspaceId': prod, 'lakehouseId': ids['PROD_LH'],
               'exportNotebookId': ids['PROD_EX'], 'deliveryNotebookId': ids['PROD_DN'],
               'emailPipelineId': email, 'credentialConnectionId': oldp['CREDENTIAL_CONNECTION_ID'],
               'reportIds': sorted(set(report_map.values())),
               'modelIds': sorted({r['datasetId'] for r in old['config']['freshnessChecks']}),
               'forbiddenDevIds': [dev, ids['DEV_LH'], ids['DEV_EX'], ids['DEV_DN'], ids['DEV_PL'], *report_map],
               'piSignageTarget': {k: oldp[k] for k in ('PLAYLIST_NAME', 'GROUP_NAME', 'GROUP_ID', 'EXPECTED_PLAYER_NAMES_JSON')}}
    validate_production_mapping(dn, pl, cfg, mapping)
    assert code_hash(ex) == frozen['exportCodeHash']
    assert code_hash(dn) == frozen['deliveryCodeHash']
    save(target + '/before.json', old)
    staged = {'sourceCommit': frozen['sourceCommit'], 'exportNotebook': ex, 'deliveryNotebook': dn,
              'pipeline': pl, 'config': cfg, 'mapping': mapping, 'devHashes': frozen['hashes']}
    save(target + '/staged.json', staged)
    for kind, item, definition in [('notebooks', ids['PROD_EX'], nb_definition(ex)),
                                   ('notebooks', ids['PROD_DN'], nb_definition(dn)),
                                   ('dataPipelines', ids['PROD_PL'], pipeline_definition(pl))]:
        api.operation('POST', f'https://api.fabric.microsoft.com/v1/workspaces/{prod}/{kind}/{item}/updateDefinition',
                      {'definition': definition}, result=False)
    save(ids['PRODROOT'] + '/config/reports.prod.json', cfg)
    assert code_hash(nb(prod, ids['PROD_EX'])) == frozen['exportCodeHash']
    assert code_hash(nb(prod, ids['PROD_DN'])) == frozen['deliveryCodeHash']
    assert digest(pipe(prod, ids['PROD_PL'])) == digest(pl)
    assert digest(read(ids['PRODROOT'] + '/config/reports.prod.json')) == digest(cfg)
    assert schedules(prod, ids['PROD_PL']) == old['schedules']
    assert schedules(dev, ids['DEV_PL']) == dev_schedules
    output = 'Files/TV-Display/validation/release-20261210-warehouse-policy/prod-acceptance'
    parameters = {'mode': 'export', 'output_files_path': output, 'pisignage_dry_run': False,
                  'pisignage_cleanup_enabled': False, 'stale_notice_enabled': False, 'freshness_wait_seconds': '0'}
    response = api.request('POST', f'https://api.fabric.microsoft.com/v1/workspaces/{prod}/items/{ids["PROD_PL"]}/jobs/instances?jobType=Pipeline',
                           {'executionData': {'parameters': parameters}})
    url = response.headers['Location']
    started = {'jobId': url.rstrip('/').split('/')[-1], 'jobUrl': url, 'output': output, 'parameters': parameters}
    save(target + '/started.json', started)
    print('PRODUCTION_PROMOTED_LIVE_TEST_STARTED', json.dumps({'jobId': started['jobId'], 'target': mapping['piSignageTarget'], 'schedulesPreserved': True}))
    return started


if __name__ == '__main__':
    promote_frozen_tv_release(globals())
