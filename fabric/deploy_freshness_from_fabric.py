"""Update tracked dev export items, preserving pipeline activities and schedule.

Call deploy_freshness(workspace, lakehouse, pinned_commit, reviewed_checks) from
a separate setup cell. Credentials remain in Fabric. No schedule is changed.
"""
import base64
import copy
import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit

import notebookutils
import requests


def deploy_freshness(workspace, lakehouse, source_commit, checks):
    if not re.fullmatch(r'[a-f0-9]{40}', source_commit):
        raise ValueError('Use an immutable reviewed source commit')
    root = f'abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{lakehouse}/Files/TV-Display'
    record = json.loads(notebookutils.fs.head(root + '/config/deployment.test.json', 100000))
    notebook_id, pipeline_id = record['notebookId'], record['pipelineId']
    api = f'https://api.fabric.microsoft.com/v1/workspaces/{workspace}'
    source = f'https://raw.githubusercontent.com/kabirutd/RaspberryPie-Display/{source_commit}/fabric/'

    def call(method, url, body=None):
        parsed = urlsplit(url)
        if parsed.scheme != 'https' or parsed.hostname not in {
            'api.fabric.microsoft.com', 'wabi-west-us-e-primary-redirect.analysis.windows.net'}:
            raise ValueError('Unexpected Fabric operation endpoint')
        r = requests.request(method, url, json=body, timeout=120, allow_redirects=False,
            headers={'Authorization':'Bearer ' + notebookutils.credentials.getToken('pbi')})
        if not 200 <= r.status_code < 300:
            raise RuntimeError(f'Fabric {method} failed: HTTP {r.status_code}')
        if r.status_code == 202:
            location = r.headers['Location']
            for _ in range(60):
                state = call('GET', location).json()
                if state['status'] == 'Succeeded':
                    return call('GET', location + '/result') if 'getDefinition' in url else r
                if state['status'] in {'Failed','Cancelled'}:
                    raise RuntimeError('Fabric definition operation failed')
                time.sleep(2)
            raise RuntimeError('Fabric definition operation timed out')
        return r

    nb_definition = call('POST', api + f'/notebooks/{notebook_id}/getDefinition?format=ipynb').json()
    pipe_definition = call('POST', api + f'/dataPipelines/{pipeline_id}/getDefinition').json()
    nb_part = next(p for p in nb_definition['definition']['parts'] if p['path'].endswith('.ipynb'))
    notebook = json.loads(base64.b64decode(nb_part['payload']))
    pipe_part = next(p for p in pipe_definition['definition']['parts'] if p['path']=='pipeline-content.json')
    pipeline = json.loads(base64.b64decode(pipe_part['payload']))
    config_path = root + '/config/reports.test.json'
    config = json.loads(notebookutils.fs.head(config_path, 100000))
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    backup = root + '/config/freshness-backups/' + stamp
    notebookutils.fs.mkdirs(backup)
    for name, obj in [('notebook-definition.json', nb_definition),
                      ('pipeline-definition.json', pipe_definition), ('reports.test.json', config)]:
        notebookutils.fs.put(backup + '/' + name, json.dumps(obj), False)
    config['freshnessChecks'] = checks
    config['settings']['timeZone'] = 'America/Chicago'

    additions = {'freshness_required':'true', 'freshness_timezone':'America/Chicago',
                 'freshness_wait_seconds':'600', 'freshness_poll_seconds':'30',
                 'freshness_retry_enabled':'true', 'freshness_retry_cutoff':'09:00',
                 'freshness_retry_delay_seconds':'900'}
    parameter_cell = next(c for c in notebook['cells'] if 'parameters' in c.get('metadata',{}).get('tags',[]))
    parameter_source = ''.join(parameter_cell['source'])
    for key, value in additions.items():
        pattern = rf'(?m)^{key}\s*=.*$'
        line = f'{key} = {value!r}'
        parameter_source = re.sub(pattern, line, parameter_source) if re.search(pattern, parameter_source) else parameter_source.rstrip() + '\n' + line + '\n'
    parameter_cell['source'] = parameter_source.splitlines(True)
    engine = requests.get(source + 'export_engine.py', timeout=60)
    engine.raise_for_status()
    engine_cell = next(c for c in notebook['cells'] if ''.join(c.get('source',[])).startswith('"""Power BI page exports'))
    engine_cell['source'] = engine.text.splitlines(True)
    runtime_cell = next(c for c in notebook['cells'] if 'result = run_exports(' in ''.join(c.get('source',[])))
    runtime = ''.join(runtime_cell['source'])
    if 'freshness_required=freshness_required' not in runtime:
        marker = 'pipeline_run_id=pipeline_run_id,'
        if runtime.count(marker) != 1:
            raise RuntimeError('Unexpected export runtime; review instead of replacing')
        runtime = runtime.replace(marker, marker + '\n    freshness_required=freshness_required, freshness_timezone=freshness_timezone,\n    freshness_wait_seconds=freshness_wait_seconds, freshness_poll_seconds=freshness_poll_seconds,')
    runtime_cell['source'] = runtime.splitlines(True)
    if 'freshness_retry_enabled=freshness_retry_enabled' not in runtime:
        runtime = runtime.replace('pipeline_run_id=pipeline_run_id,',
            'pipeline_run_id=pipeline_run_id,\n    freshness_retry_enabled=freshness_retry_enabled, freshness_retry_cutoff=freshness_retry_cutoff,\n    freshness_retry_delay_seconds=freshness_retry_delay_seconds,')
        runtime_cell['source'] = runtime.splitlines(True)
    for cell in notebook['cells']:
        if cell['cell_type']=='code':
            cell['outputs']=[]
            cell['execution_count']=None
            compile(''.join(cell['source']), '<notebook>', 'exec')
    props = pipeline['properties']
    activity = next(a for a in props['activities'] if a['name']=='Export_Report_Images_To_OneLake')
    if activity['typeProperties']['notebookId'] != notebook_id:
        raise RuntimeError('Export activity points at an unexpected notebook')
    activity['policy'].update(retry=3, retryIntervalInSeconds=900,
        retryConditions={'type':'Expression', 'value':
            "@contains(activity('Export_Report_Images_To_OneLake').Error.Message, 'TV_DISPLAY_STALE_RETRYABLE:')"})
    for key, value in additions.items():
        props['parameters'][key] = {'type':'String','defaultValue':value}
        activity['typeProperties']['parameters'][key] = {'type':'string',
            'value':{'value':f'@string(pipeline().parameters.{key})','type':'Expression'}}
    # All unrelated definition parts, activities, dependencies and parameters survive.
    notebookutils.fs.put(config_path, json.dumps(config, indent=2), True)
    notebookutils.notebook.updateDefinition('NB_TV_Display_Export_Parameterized', notebook, workspaceId=workspace)
    pipe_part['payload'] = base64.b64encode(json.dumps(pipeline).encode()).decode()
    call('POST', api + f'/dataPipelines/{pipeline_id}/updateDefinition',
         {'definition':pipe_definition['definition']})
    stale = copy.deepcopy(config)
    for rule in stale['freshnessChecks']:
        rule['query'] = 'EVALUATE ROW("DataAsOf", DATE(2000,1,1) + TIME(12,0,0))'
    notebookutils.fs.put(root + '/config/reports.freshness-stale.test.json', json.dumps(stale,indent=2), True)
    result = {'status':'FreshnessGuardDeployed','sourceCommit':source_commit,
              'notebookId':notebook_id,'pipelineId':pipeline_id,'timeZone':'America/Chicago',
              'required':True,'modelChecks':len(checks),'backupPath':backup,
              'scheduleChanged':False}
    result['morningRetries'] = {'additionalAttempts':3,'intervalSeconds':900,'cutoffCentral':'09:00'}
    notebookutils.fs.put(root + '/config/freshness-deployment.test.json', json.dumps(result,indent=2), True)
    print(json.dumps(result))
    return result
