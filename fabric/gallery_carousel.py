"""Wire the isolated dev gallery to the native SharePoint file connector.

No credentials, HTTP requests, schedule changes, deletes, or TV item updates.
The connection is an approved SharePoint OAuth reference, not a Graph token.
"""
import copy
import uuid
from gallery_manifest_pipeline import manifest_pipeline


def wire_carousel(pipeline, *, connection_id, workspace_id, lakehouse_id,
                  include_lossless_html=True):
    for value in (connection_id, workspace_id, lakehouse_id):
        uuid.UUID(value)
    if (workspace_id, lakehouse_id) != (
        '6b0aa155-8df2-4c63-b7f5-4480e7126d9b',
        '8c4f1204-7d92-4e8c-a705-7283a4be4bb5',
    ):
        raise ValueError('Only the approved isolated dev storage is supported')
    result = copy.deepcopy(pipeline)
    actions = result['properties']['activities']
    if len(actions) != 2 or actions[0]['name'] != 'Prepare_Or_Stage_Gallery' or actions[1]['type'] != 'IfCondition':
        raise ValueError('Expected the reference-based dev generation/mail flow')
    generate, email = actions
    if result['properties']['parameters']['SEND_EMAIL_TEST']['defaultValue'] is not False:
        raise ValueError('Self email must remain disabled by default')
    generate['typeProperties']['parameters']['STAGE_CAROUSEL_IMAGES'] = {'type': 'bool', 'value': True}
    previous = generate['name']
    uploads = []
    # Construct one connector endpoint, then parameterize it through the manifest
    # adapter below. No list of report filenames is embedded in the pipeline.
    for number, filename in enumerate(('manifest-item.png',), 1):
        upload = dict(name=f'Upload_Carousel_Image_{number}', type='Copy',
            dependsOn=[dict(activity=previous, dependencyConditions=['Succeeded'])],
            policy=dict(timeout='0.00:10:00', retry=0, retryIntervalInSeconds=30,
                        secureInput=True, secureOutput=True),
            typeProperties=dict(
                source=dict(type='BinarySource',
                    storeSettings=dict(type='LakehouseReadSettings', recursive=True),
                    formatSettings=dict(type='BinaryReadSettings'),
                    datasetSettings=dict(annotations=[], type='Binary',
                        connectionSettings=dict(name='LH_TV_Display', properties=dict(
                            annotations=[], type='Lakehouse', typeProperties=dict(
                                workspaceId=workspace_id, artifactId=lakehouse_id, rootFolder='Files'))),
                        typeProperties=dict(location=dict(type='LakehouseLocation', fileName=filename,
                            folderPath=dict(type='Expression', value="@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).carouselImagesPath"))))),
                sink=dict(type='BinarySink', storeSettings=dict(type='SharePointOnlineFileWriteSettings'),
                    datasetSettings=dict(annotations=[], type='Binary',
                        typeProperties=dict(location=dict(type='SharePointOnlineFileLocation',
                            folderPath='Power BI Gallery Dev', fileName=filename)),
                        externalReferences=dict(connection=connection_id))),
                enableStaging=False))
        uploads.append(upload)
        previous = upload['name']
    if include_lossless_html:
        result['properties']['parameters']['SHAREPOINT_HTML_FILENAME'] = dict(
            type='String', defaultValue='power-bi-gallery-latest.html')
        generate['typeProperties']['parameters'].update(
            STAGE_LOSSLESS_HTML=dict(type='bool', value=True),
            SHAREPOINT_HTML_FILENAME=dict(type='string', value=dict(
                type='Expression', value='@pipeline().parameters.SHAREPOINT_HTML_FILENAME')))
        for name, field in [('Upload_Lossless_HTML_Archive', 'losslessArchiveFilename'),
                            ('Upload_Lossless_HTML_Latest', 'losslessLatestFilename')]:
            upload = copy.deepcopy(uploads[-1])
            upload['name'] = name
            upload['dependsOn'] = [dict(activity=previous, dependencyConditions=['Succeeded'])]
            upload['typeProperties']['source']['datasetSettings']['typeProperties']['location'].update(
                fileName='index.html', folderPath=dict(type='Expression', value=
                    "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).losslessHtmlPath"))
            upload['typeProperties']['sink']['datasetSettings']['typeProperties']['location'].update(
                folderPath='SitePages', fileName=dict(type='Expression', value=
                    "@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue)." + field))
            uploads.append(upload)
            previous = name
    email['dependsOn'] = [dict(activity=previous, dependencyConditions=['Succeeded'])]
    for side in ('ifTrueActivities', 'ifFalseActivities'):
        for activity in email['typeProperties'].get(side, []):
            if activity.get('type') == 'TridentNotebook':
                activity['typeProperties']['parameters'].update(
                    PUBLICATION_CONFIRMED=dict(type='bool', value=include_lossless_html),
                    ENVIRONMENT=dict(type='string', value=dict(type='Expression',
                        value='@pipeline().parameters.ENVIRONMENT')))
    result['properties']['activities'] = [generate, *uploads, email]
    from gallery_latest_pipeline import with_latest_compatibility
    wired = manifest_pipeline(result)
    return with_latest_compatibility(wired) if include_lossless_html else wired
