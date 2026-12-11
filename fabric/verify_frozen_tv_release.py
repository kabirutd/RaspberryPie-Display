"""Read back a completed TV production acceptance; write only its private audit.

The caller must load the runtime modules from the frozen source commit first.
No model refresh, delivery, definition update, credential retrieval or deletion
is performed here. Workspace names locate the existing dev release journal.
"""
import base64
import io
import json
import tempfile
import sys
from pathlib import Path

if __name__ == '__main__':
    import requests
    import notebookutils
    _runtime = tempfile.TemporaryDirectory()
    _source = 'addacf6ddf4eada702f8a1750ca841d08481ab41'
    for _name in ('production_migration', 'pisignage_promotion', 'release_promotion',
                  'pisignage_deploy', 'pisignage_delivery', 'pisignage_cleanup'):
        _response = requests.get(f'https://raw.githubusercontent.com/kabirutd/RaspberryPie-Display/{_source}/fabric/{_name}.py', timeout=60)
        _response.raise_for_status()
        (Path(_runtime.name) / (_name + '.py')).write_text(_response.text, encoding='utf-8')
    sys.path.insert(0, _runtime.name)

from production_migration import FabricAPI, digest, notebook_parameters
from pisignage_promotion import code_hash, validate_production_mapping
from release_promotion import release_hashes
from pisignage_deploy import SourceStore, validate_fresh_batch
from pisignage_delivery import read_batch


def verify_frozen_tv_release(utils):
    api = FabricAPI(utils)
    def read(uri):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'data'
            assert utils.fs.cp(uri, path.as_uri(), False) is not False
            return json.loads(path.read_text(encoding='utf-8-sig'))
    def nb(ws, item):
        definition = api.definition(ws, 'notebooks', item, 'ipynb')
        return json.loads(base64.b64decode(next(p['payload'] for p in definition['parts'] if p['path'].endswith('.ipynb'))))
    def pipe(ws, item):
        definition = api.definition(ws, 'dataPipelines', item)
        return json.loads(base64.b64decode(next(p['payload'] for p in definition['parts'] if p['path'] == 'pipeline-content.json')))
    def schedules(ws, item):
        return api.request('GET', f'https://api.fabric.microsoft.com/v1/workspaces/{ws}/items/{item}/jobs/Pipeline/schedules').json()
    workspaces, url = [], 'https://api.fabric.microsoft.com/v1/workspaces'
    while url:
        response = api.request('GET', url).json()
        workspaces += response['value']
        url = response.get('continuationUri')
    devs = [w for w in workspaces if w['displayName'] == 'Data Platform - Dev & Test']
    assert len(devs) == 1
    dev = devs[0]['id']
    items = api.inventory(dev)
    lakes = [i for i in items if i['displayName'] == 'LH_TV_Display' and i['type'] == 'Lakehouse']
    pipelines = [i for i in items if i['displayName'] == 'PL_TV_Display_Export_Parameterized' and i['type'] == 'DataPipeline']
    assert len(lakes) == len(pipelines) == 1
    devroot = f'abfss://{dev}@onelake.dfs.fabric.microsoft.com/{lakes[0]["id"]}/Files/TV-Display'
    release = devroot + '/validation/release-20261210-warehouse-policy'
    frozen, olddev, oldprod = [read(release + '/' + name) for name in ('dev.frozen.json', 'dev.before.json', 'prod.before.json')]
    oldex = notebook_parameters(oldprod['exportNotebook'])
    prod = oldex['output_workspace_id']
    prodroot = f'abfss://{prod}@onelake.dfs.fabric.microsoft.com/{oldex["output_lakehouse_id"]}/Files/TV-Display'
    target = prodroot + '/validation/release-20261210-warehouse-policy'
    staged, started = [read(target + '/' + name) for name in ('staged.json', 'started.json')]
    mapping = staged['mapping']
    state = api.request('GET', started['jobUrl']).json()
    assert state['status'] == 'Completed', 'Production acceptance is not successfully completed'
    prodpl = started['jobUrl'].split('/items/')[1].split('/')[0]
    ex, dn, pl = nb(prod, mapping['exportNotebookId']), nb(prod, mapping['deliveryNotebookId']), pipe(prod, prodpl)
    cfg = read(prodroot + '/config/reports.prod.json')
    assert code_hash(ex) == frozen['exportCodeHash']
    assert code_hash(dn) == frozen['deliveryCodeHash']
    assert notebook_parameters(ex) == notebook_parameters(staged['exportNotebook'])
    assert notebook_parameters(dn) == notebook_parameters(staged['deliveryNotebook'])
    assert digest(pl) == digest(staged['pipeline']) and digest(cfg) == digest(staged['config'])
    validate_production_mapping(dn, pl, cfg, mapping)
    assert schedules(prod, prodpl) == oldprod['schedules']
    assert schedules(dev, pipelines[0]['id']) == olddev['schedules']
    devpl = pipe(dev, pipelines[0]['id'])
    devex = next(a['typeProperties']['notebookId'] for a in devpl['properties']['activities'] if a['name'] == 'Export_Report_Images_To_OneLake')
    devdn = next(a['typeProperties']['notebookId'] for a in devpl['properties']['activities'] if a['name'] == 'NB_PiSignage_Deploy')
    assert release_hashes(nb(dev, devex), devpl, read(devroot + '/config/reports.test.json')) == frozen['hashes']
    assert code_hash(nb(dev, devdn)) == frozen['deliveryCodeHash']
    assert read(prodroot + '/latest.json') == oldprod['latest'], 'Isolated test changed daily latest pointer'
    p = notebook_parameters(dn)
    p.update(SOURCE_FILES_PATH=started['output'], PIPELINE_RUN_ID=started['jobId'], DRY_RUN=False,
             FRESHNESS_OVERRIDE=False, FRESHNESS_OVERRIDE_REASON='')
    store = SourceStore(utils, p)
    p['RUN_ID'] = store.read_json('latest.json')['runId']
    manifest, images = read_batch(store, p['RUN_ID'], environment='prod', max_age_hours=12)
    validate_fresh_batch(manifest, cfg, p, read_json=store.read_json)
    assert len(images) == 6 and {i['imageName'] for i in images} == {i['imageName'] for i in cfg['images']}
    assert manifest['pipelineRunId'] == started['jobId']
    assert len(manifest['modelRefreshes']) == 2 and all(r['status'] == 'Completed' for r in manifest['modelRefreshes'])
    for phase in ('beforeExport', 'beforePublication'):
        evidence = manifest['freshness'][phase]
        assert len(evidence) == 1 and evidence[0]['passed'] is True
    delivery = store.read_json('delivery/results/' + p['RUN_ID'] + '.live.json')
    assert delivery['status'] == 'DeploymentAccepted' and delivery['groupDeploymentRequested'] is True
    record = {'status': 'Accepted', 'sourceCommit': frozen['sourceCommit'], 'pipelineRunId': started['jobId'],
              'runId': p['RUN_ID'], 'manifest': manifest, 'delivery': delivery, 'mapping': mapping,
              'allSixPngHashesVerified': True, 'codeHashes': {'export': code_hash(ex), 'delivery': code_hash(dn)},
              'schedulesPreserved': True, 'dailyLatestPreserved': True,
              'warningEmailsSentByAcceptance': False, 'physicalPlaybackVerified': False}
    assert utils.fs.put(target + '/acceptance.json', json.dumps(record), True) is not False
    print('PRODUCTION_ACCEPTANCE_VERIFIED', json.dumps({k: record[k] for k in ('status', 'pipelineRunId', 'runId', 'allSixPngHashesVerified', 'schedulesPreserved', 'physicalPlaybackVerified')}))
    print('WAREHOUSE_EVIDENCE', json.dumps(manifest['freshness']))
    print('DELIVERY', json.dumps(delivery))
    # Visual check of the exact delivered Warehouse PNG headers; no external upload.
    from PIL import Image
    headers = []
    for image in images:
        if image['imageName'].lower().startswith('warehouse'):
            opened = Image.open(io.BytesIO(image['payload'])).convert('RGB')
            headers.append(opened.crop((0, 0, opened.width, min(200, opened.height))))
    if headers:
        montage = Image.new('RGB', (max(i.width for i in headers), sum(i.height for i in headers)), 'white')
        y = 0
        for header in headers:
            montage.paste(header, (0, y)); y += header.height
        display(montage)
    return record


if __name__ == '__main__':
    verify_frozen_tv_release(notebookutils)
