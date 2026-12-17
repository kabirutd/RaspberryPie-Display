"""Append scoped carousel cleanup after successful image/HTML publication."""
import copy


def with_carousel_cleanup(pipeline, *, workspace_id, notebook_id):
    result=copy.deepcopy(pipeline)
    props=result['properties'];actions=props['activities']
    if any(a['name'] in ('Optional_Carousel_Cleanup','Plan_Carousel_Cleanup') for a in actions):
        raise ValueError('Cleanup already wired; reconcile its tested definition')
    names=[a['name'] for a in actions]
    if names[:4]!=['Prepare_Or_Stage_Gallery','Upload_Carousel_Images','Upload_Lossless_HTML_Archive','Upload_Lossless_HTML_Latest']:
        raise ValueError('Expected the tested manifest-driven publication contract')
    props['parameters'].update(CAROUSEL_CLEANUP_ENABLED=dict(type='Bool',defaultValue=False),
                               CAROUSEL_DELETE_ENABLED=dict(type='Bool',defaultValue=False))
    props['concurrency']=1
    expression=lambda s:dict(type='Expression',value=s)
    policy=dict(timeout='0.00:15:00',retry=0,secureInput=True,secureOutput=True)
    upload=actions[1]['typeProperties']['activities'][0]
    sp=copy.deepcopy(upload['typeProperties']['sink']['datasetSettings'])
    sp['typeProperties']['location'].pop('fileName',None)
    sp['typeProperties']['location']['folderPath']=expression('@pipeline().parameters.CAROUSEL_FOLDER_PATH')
    lake=copy.deepcopy(upload['typeProperties']['source']['datasetSettings'])

    def depends(name):return [dict(activity=name,dependencyConditions=['Succeeded'])]
    def inventory(name,after=None):
        return dict(name=name,type='GetMetadata',dependsOn=depends(after) if after else [],policy=policy,
            typeProperties=dict(datasetSettings=copy.deepcopy(sp),fieldList=['childItems'],
                storeSettings=dict(type='SharePointOnlineFileReadSettings',recursive=False)))
    def helper(name,mode,after):
        return dict(name=name,type='TridentNotebook',dependsOn=depends(after),policy=policy,
            typeProperties=dict(workspaceId=workspace_id,notebookId=notebook_id,parameters={
                'ENVIRONMENT':dict(type='string',value=expression('@pipeline().parameters.ENVIRONMENT')),
                'WORKSPACE_ID':dict(type='string',value=expression('@pipeline().parameters.OUTPUT_WORKSPACE_ID')),
                'LAKEHOUSE_ID':dict(type='string',value=expression('@pipeline().parameters.OUTPUT_LAKEHOUSE_ID')),
                'RUN_ID':dict(type='string',value=expression('@pipeline().RunId')),
                'MODE':dict(type='string',value=mode),
                'CAROUSEL_FOLDER_PATH':dict(type='string',value=expression('@pipeline().parameters.CAROUSEL_FOLDER_PATH')),
                'PUBLICATION_CONFIRMED':dict(type='bool',value=True),
                'CLEANUP_ENABLED':dict(type='bool',value=expression('@pipeline().parameters.CAROUSEL_CLEANUP_ENABLED')),
                'DELETE_ENABLED':dict(type='bool',value=expression('@pipeline().parameters.CAROUSEL_DELETE_ENABLED')),
                'PUBLICATION_JSON':dict(type='string',value=expression("@string(activity('Prepare_Or_Stage_Gallery').output.result.exitValue)")),
                'INVENTORY_JSON':dict(type='string',value=expression("@string(activity('"+('Read_Carousel_Inventory_After' if mode=='commit' else 'Read_Carousel_Inventory')+"').output.childItems)"))
            }))
    backup_source=dict(type='BinarySource',storeSettings=dict(type='SharePointOnlineFileReadSettings',recursive=False),
                       formatSettings=dict(type='BinaryReadSettings'),datasetSettings=copy.deepcopy(sp))
    backup_source['datasetSettings']['typeProperties']['location']['fileName']=expression('@item().name')
    backup_sink=dict(type='BinarySink',storeSettings=dict(type='LakehouseWriteSettings'),datasetSettings=lake)
    backup_sink['datasetSettings']['typeProperties']['location'].update(fileName=expression('@item().name'),
        folderPath=expression("@json(activity('Plan_Carousel_Cleanup').output.result.exitValue).backupFolder"))
    backup=dict(name='Backup_Retired_Carousel_Image',type='Copy',dependsOn=[],policy=policy,
                typeProperties=dict(source=backup_source,sink=backup_sink,enableStaging=False))
    backup_loop=dict(name='Backup_Retired_Carousel_Images',type='ForEach',dependsOn=depends('Plan_Carousel_Cleanup'),
        typeProperties=dict(isSequential=True,items=expression("@json(activity('Plan_Carousel_Cleanup').output.result.exitValue).candidates"),activities=[backup]))
    delete_dataset=copy.deepcopy(sp)
    delete_dataset['typeProperties']['location']['fileName']=expression('@item().name')
    remove=dict(name='Remove_Verified_Retired_Image',type='Delete',dependsOn=[],policy=policy,
        typeProperties=dict(datasetSettings=delete_dataset,storeSettings=dict(type='SharePointOnlineFileReadSettings',recursive=False),enableLogging=False))
    remove_loop=dict(name='Remove_Verified_Retired_Images',type='ForEach',dependsOn=depends('Verify_Carousel_Backups'),
        typeProperties=dict(isSequential=True,items=expression("@json(activity('Verify_Carousel_Backups').output.result.exitValue).deleteCandidates"),activities=[remove]))
    sequence=[inventory('Read_Carousel_Inventory'),helper('Plan_Carousel_Cleanup','plan','Read_Carousel_Inventory'),
        backup_loop,helper('Verify_Carousel_Backups','verify','Backup_Retired_Carousel_Images'),remove_loop,
        inventory('Read_Carousel_Inventory_After','Remove_Verified_Retired_Images'),
        helper('Commit_Carousel_Cleanup','commit','Read_Carousel_Inventory_After')]
    # Fabric rejects ForEach under IfCondition. Keep loops at the top level;
    # disabled helpers return empty candidate lists without reading policy/state.
    from gallery_latest_pipeline import COMPATIBILITY
    boundary = 5 if len(names) > 4 and names[4] == COMPATIBILITY else 4
    publication_end = names[boundary - 1]
    sequence[0]['dependsOn']=depends(publication_end)
    for action in actions[boundary:]:
        for dependency in action.get('dependsOn',[]):
            if dependency['activity']==publication_end:dependency['activity']='Commit_Carousel_Cleanup'
    props['activities']=[*actions[:boundary],*sequence,*actions[boundary:]]
    return result
