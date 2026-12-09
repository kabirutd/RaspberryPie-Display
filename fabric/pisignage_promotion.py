"""Freeze and map accepted piSignage delivery artifacts; no cloud calls here."""
import copy
import hashlib
import json
from production_migration import notebook_parameters, set_notebook_parameters

ALLOWED_MAPPING = {
    'ENVIRONMENT','SOURCE_WORKSPACE_ID','SOURCE_LAKEHOUSE_ID','SOURCE_FILES_PATH',
    'REPORT_CONFIG_PATH','BASE_URL','USERNAME','CREDENTIAL_CONNECTION_ID',
    'PLAYLIST_NAME','GROUP_NAME','GROUP_ID','EXPECTED_PLAYER_NAMES_JSON',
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
