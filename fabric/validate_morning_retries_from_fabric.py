"""Isolated, unscheduled dev verification of Fabric conditional notebook retries.

Run in a separate setup cell. Real report queries/PNG exports use the existing
dev configuration, but all test outputs go under validation/, never its latest.
"""
import base64
import copy
import json
import time
import uuid
from urllib.parse import urlsplit

import notebookutils
import requests


def request(method, url, body=None):
    if urlsplit(url).hostname not in {'api.fabric.microsoft.com',
            'wabi-west-us-e-primary-redirect.analysis.windows.net'}:
        raise ValueError('Unexpected Fabric endpoint')
    response = requests.request(method, url, json=body, timeout=120,
        headers={'Authorization':'Bearer '+notebookutils.credentials.getToken('pbi')})
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f'Fabric request failed: HTTP {response.status_code}')
    return response


def operation(method, url, body=None):
    response = request(method, url, body)
    if response.status_code != 202:
        return response.json()
    location = response.headers['Location']
    for _ in range(90):
        state = request('GET', location).json()
        if state['status'] == 'Succeeded':
            return request('GET', location + '/result').json()
        if state['status'] in {'Failed','Cancelled'}:
            raise RuntimeError('Fabric operation failed')
        time.sleep(2)
    raise RuntimeError('Fabric operation timed out')


def prepare(workspace, lakehouse):
    api = f'https://api.fabric.microsoft.com/v1/workspaces/{workspace}'
    root = f'abfss://{workspace}@onelake.dfs.fabric.microsoft.com/{lakehouse}/Files/TV-Display'
    deployed = json.loads(notebookutils.fs.head(root+'/config/deployment.test.json',100000))
    nbdef = operation('POST', api+'/notebooks/'+deployed['notebookId']+'/getDefinition?format=ipynb')
    nb = json.loads(base64.b64decode(next(p for p in nbdef['definition']['parts'] if p['path'].endswith('.ipynb'))['payload']))
    pd = operation('POST', api+'/dataPipelines/'+deployed['pipelineId']+'/getDefinition')
    pipe = json.loads(base64.b64decode(next(p for p in pd['definition']['parts'] if p['path']=='pipeline-content.json')['payload']))
    parameter = next(c for c in nb['cells'] if 'parameters' in c.get('metadata',{}).get('tags',[]))
    parameter['source'] += ["\nvalidation_scenario = 'exhaust'\n"]
    runtime = next(c for c in nb['cells'] if 'result = run_exports(' in ''.join(c.get('source',[])))
    source = ''.join(runtime['source'])
    marker = 'config = store.read_json(config_uri)'
    fixture = '''
# Test-only fixture. Current model queries stay unchanged in the dev config.
previous = store.read_optional('freshness-retries/' + guid(pipeline_run_id) + '.json')
attempt = int((previous or {}).get('attempt', 0)) + 1
if validation_scenario == 'exhaust' or (validation_scenario == 'recover' and attempt == 1):
    for rule in config['freshnessChecks']:
        rule['query'] = 'EVALUATE ROW("DataAsOf", DATE(2000,1,1) + TIME(12,0,0))'
elif validation_scenario == 'other':
    config['freshnessChecks'] = []
elif validation_scenario != 'recover':
    raise ValueError('Unknown validation scenario')
'''
    assert source.count(marker) == 1
    runtime['source'] = source.replace(marker, marker+'\n'+fixture).splitlines(True)
    for cell in nb['cells']:
        if cell['cell_type'] == 'code':
            compile(''.join(cell['source']), '<validation>', 'exec')
            cell.update(outputs=[],execution_count=None)
    tag = uuid.uuid4().hex[:10]
    nbitem = operation('POST', api+'/notebooks', {'displayName':'NB_TV_Retry_Validation_'+tag,
        'description':'Unscheduled dev retry verification; isolated PNG outputs.',
        'definition':{'format':'ipynb','parts':[{'path':'notebook-content.ipynb',
            'payloadType':'InlineBase64','payload':base64.b64encode(json.dumps(nb).encode()).decode()}]}})
    props = pipe['properties']
    props['parameters']['validation_scenario'] = {'type':'String','defaultValue':'exhaust'}
    activity = props['activities'][0]
    activity['typeProperties']['notebookId'] = nbitem['id']
    activity['typeProperties']['parameters']['validation_scenario'] = {'type':'string',
        'value':{'type':'Expression','value':'@string(pipeline().parameters.validation_scenario)'}}
    activity['policy'].update(retry=3,retryIntervalInSeconds=30)
    for key,value in {'freshness_wait_seconds':'0','freshness_retry_delay_seconds':'30',
            'freshness_retry_cutoff':'23:59','mode':'export'}.items():
        props['parameters'][key]['defaultValue'] = value
    props['description'] = 'Unscheduled retry validation: 30-second intervals, isolated outputs.'
    pipeitem = operation('POST', api+'/dataPipelines', {'displayName':'PL_TV_Retry_Validation_'+tag,
        'definition':{'parts':[{'path':'pipeline-content.json','payloadType':'InlineBase64',
            'payload':base64.b64encode(json.dumps(pipe).encode()).decode()}]}})
    record = {'workspace':workspace,'lakehouse':lakehouse,'root':root,'tag':tag,
        'notebookId':nbitem['id'],'pipelineId':pipeitem['id'],'runs':{},
        'baselineLatest':json.loads(notebookutils.fs.head(root+'/latest.json',100000))}
    notebookutils.fs.put(root+'/config/retry-validation.test.json',json.dumps(record),True)
    print(json.dumps({k:v for k,v in record.items() if k not in {'root','baselineLatest'}}))
    return record


def start(record, scenario):
    assert scenario in {'exhaust','recover','other'} and scenario not in record['runs']
    api = f"https://api.fabric.microsoft.com/v1/workspaces/{record['workspace']}"
    output = 'Files/TV-Display/validation/retries-'+record['tag']+'/'+scenario
    response = request('POST',api+'/items/'+record['pipelineId']+'/jobs/instances?jobType=Pipeline',
        {'executionData':{'parameters':{'validation_scenario':scenario,'output_files_path':output}}})
    record['runs'][scenario] = {'location':response.headers['Location'],'output':output}
    notebookutils.fs.put(record['root']+'/config/retry-validation.test.json',json.dumps(record),True)
    print(scenario, response.status_code)


def inspect(record, scenario):
    run = record['runs'][scenario]
    job = request('GET',run['location']).json()
    base = record['root'].split('/Files/')[0]+'/'+run['output']
    checkpoint = base+'/freshness-retries/'+job['id']+'.json'
    evidence = json.loads(notebookutils.fs.head(checkpoint,100000)) if notebookutils.fs.exists(checkpoint) else None
    unchanged = json.loads(notebookutils.fs.head(record['root']+'/latest.json',100000)) == record['baselineLatest']
    result = {'scenario':scenario,'status':job['status'],'attempt':(evidence or {}).get('attempt'),
        'checkpointStatus':(evidence or {}).get('status'),'mainLatestUnchanged':unchanged,
        'jobId':job['id']}
    if job['status'] in {'Completed','Failed','Cancelled'}:
        expected = {'exhaust':(4,'Failed'),'recover':(2,'Completed'),'other':(1,'Failed')}
        count,status = expected[scenario]
        result['passed'] = unchanged and result['attempt']==count and result['status']==status
        if scenario == 'recover' and job['status']=='Completed':
            latest = json.loads(notebookutils.fs.head(base+'/latest.json',100000))
            manifest = json.loads(notebookutils.fs.head(base+'/'+latest['manifestPath'],100000))
            result['imageCount'] = len(manifest['images'])
            result['freshnessPassed'] = all(e['passed'] for entries in manifest['freshness'].values() for e in entries)
            result['passed'] &= result['freshnessPassed'] and result['imageCount'] > 0
        else:
            result['noImagesPublished'] = not notebookutils.fs.exists(base+'/latest.json')
            result['passed'] &= result['noImagesPublished']
        run['result'] = result
        notebookutils.fs.put(record['root']+'/config/retry-validation.test.json',json.dumps(record),True)
    print(json.dumps(result))
    return result
