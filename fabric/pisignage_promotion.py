"""Freeze and map accepted piSignage delivery artifacts; no cloud calls here."""
import copy
import hashlib
import json
from production_migration import notebook_parameters, set_notebook_parameters

ALLOWED_MAPPING = {
    'ENVIRONMENT','SOURCE_WORKSPACE_ID','SOURCE_LAKEHOUSE_ID','SOURCE_FILES_PATH',
    'REPORT_CONFIG_PATH','BASE_URL','USERNAME','CREDENTIAL_CONNECTION_ID',
    'PLAYLIST_NAME','GROUP_NAME','GROUP_ID','EXPECTED_PLAYER_NAMES_JSON',
    'DEPLOY_GROUP','ALLOWED_PLAYLIST_GROUP_IDS_JSON','STATE_FILES_PATH',
}


def code_hash(nb):
    cells=[{'cell_type':c['cell_type'],'source':''.join(c['source']).replace('\r\n','\n')}
           for c in nb['cells'] if 'parameters' not in c.get('metadata',{}).get('tags',[])]
    return hashlib.sha256(json.dumps(cells,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def map_notebook(accepted_dev, expected_hash, target):
    if code_hash(accepted_dev) != expected_hash:
        raise ValueError('Dev code changed after acceptance; retest before promotion')
    if set(target)-ALLOWED_MAPPING:
        raise ValueError('Only reviewed environment/target mappings may change during promotion')
    required={'ENVIRONMENT','SOURCE_WORKSPACE_ID','SOURCE_LAKEHOUSE_ID','REPORT_CONFIG_PATH','CREDENTIAL_CONNECTION_ID','GROUP_ID','PLAYLIST_NAME'}
    if not required.issubset(target) or target['ENVIRONMENT']!='prod':
        raise ValueError('Explicit production mappings are required')
    result=set_notebook_parameters(accepted_dev,{**target,'DRY_RUN':True,'RUN_ID':'','PIPELINE_RUN_ID':''})
    if code_hash(result)!=expected_hash:
        raise ValueError('Promotion changed the tested code')
    return result


def require_delivery_acceptance(record):
    checks=['actualDevPipelinePassed','allConfiguredPngsVerified','apiDryRunPassed',
            'exclusiveLockVerified','livePilotPassed','repeatRunPassed','failureAlertsAccepted',
            'devScheduleOff']
    if any(record.get(key) is not True for key in checks):
        raise ValueError('Production promotion held: incomplete dev acceptance checks')
    if not record.get('pipelineRunIds') or not record.get('codeHash'):
        raise ValueError('Missing private acceptance evidence')
    return copy.deepcopy(record)


def validate_production_mapping(nb, pipeline, config, mapping):
    """Fail closed on unintended dev references in deployed parameters/configuration."""
    params=notebook_parameters(nb)
    props=pipeline['properties']
    defaults={k:v.get('defaultValue') for k,v in props['parameters'].items()}
    required={'workspaceId','lakehouseId','exportNotebookId','deliveryNotebookId','emailPipelineId',
              'credentialConnectionId','reportIds','modelIds','forbiddenDevIds'}
    if not required.issubset(mapping):raise ValueError('Incomplete reviewed production mapping')
    expected={
        'environment':'prod','config_workspace_id':mapping['workspaceId'],
        'config_lakehouse_id':mapping['lakehouseId'],'config_files_path':'Files/TV-Display/config/reports.prod.json',
        'output_workspace_id':mapping['workspaceId'],'output_lakehouse_id':mapping['lakehouseId'],
        'pisignage_connection_id':mapping['credentialConnectionId'],
        'freshness_required':'true','freshness_retry_enabled':'true',
    }
    if any(defaults.get(k)!=v for k,v in expected.items()):
        raise ValueError('Production pipeline defaults do not match reviewed mappings')
    if params.get('ENVIRONMENT')!='prod' or params.get('SOURCE_WORKSPACE_ID')!=mapping['workspaceId'] or params.get('SOURCE_LAKEHOUSE_ID')!=mapping['lakehouseId'] or params.get('CREDENTIAL_CONNECTION_ID')!=mapping['credentialConnectionId']:
        raise ValueError('Production notebook parameters do not match reviewed mappings')
    if 'piSignageTarget' in mapping:
        target=mapping['piSignageTarget']
        for notebook_key,pipeline_key in [('PLAYLIST_NAME','pisignage_playlist'),('GROUP_NAME','pisignage_group'),('GROUP_ID','pisignage_group_id'),('EXPECTED_PLAYER_NAMES_JSON','pisignage_players_json')]:
            if params.get(notebook_key)!=target[notebook_key] or defaults.get(pipeline_key)!=target[notebook_key]:
                raise ValueError('Production piSignage target mapping mismatch')
        if defaults.get('pisignage_deploy_group') is not True or defaults.get('pisignage_cleanup_enabled') is not True:
            raise ValueError('Production deployment and protected cleanup must be enabled')
        if defaults.get('pisignage_cleanup_keep_batches')!=2:raise ValueError('Production must retain two good batches')
    if config.get('environment')!='prod':raise ValueError('Production report configuration expected')
    if {r['reportId'] for r in config['images']}!=set(mapping['reportIds']):
        raise ValueError('Unexpected production reports')
    if any(r.get('workspaceId')!=mapping['workspaceId'] for r in config['images']):
        raise ValueError('Unexpected report workspace')
    if any(r.get('datasetWorkspaceId')!=mapping['workspaceId'] or r.get('datasetId') not in mapping['modelIds'] for r in config.get('freshnessChecks',[])+config.get('freshnessExemptReports',[])):
        raise ValueError('Unexpected model dependency')
    def all_activities(activities):
        for activity in activities:
            yield activity
            for key in ('ifTrueActivities','ifFalseActivities'):
                yield from all_activities(activity.get('typeProperties',{}).get(key,[]))
    for activity in all_activities(props['activities']):
        tp=activity.get('typeProperties',{})
        if activity['type']=='TridentNotebook':
            expected_id=mapping['deliveryNotebookId'] if activity['name']=='NB_PiSignage_Deploy' else mapping['exportNotebookId']
            if tp.get('workspaceId')!=mapping['workspaceId'] or tp.get('notebookId')!=expected_id:
                raise ValueError('Notebook activity has an unmapped reference')
        if activity['type']=='InvokePipeline' and (tp.get('workspaceId')!=mapping['workspaceId'] or tp.get('pipelineId')!=mapping['emailPipelineId']):
            raise ValueError('Email pipeline has an unmapped reference')
    payload=json.dumps({'notebookParameters':params,'pipeline':pipeline,'config':config})
    if any(value and value in payload for value in mapping['forbiddenDevIds']):
        raise ValueError('A dev resource ID remains in production parameters/configuration')
    return True
