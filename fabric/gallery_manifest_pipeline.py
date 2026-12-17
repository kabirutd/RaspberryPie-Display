"""Replace fixed gallery PNG copies with one manifest-driven ForEach.

No credentials, network requests, deletes, or changes to the TV producer.
"""
import copy

SELECTION_EXPRESSION = "@if(equals(pipeline().parameters.GALLERY_IMAGES_JSON, null), 'null', string(pipeline().parameters.GALLERY_IMAGES_JSON))"


def normalize_selection_parameter(pipeline):
    """Serialize null/arrays before the notebook service checks String inputs."""
    result = copy.deepcopy(pipeline)
    matches = [a for a in result['properties']['activities']
               if a['name'] == 'Prepare_Or_Stage_Gallery']
    if len(matches) != 1:
        raise ValueError('Expected one gallery preparation activity')
    matches[0]['typeProperties']['parameters']['GALLERY_IMAGES_JSON'] = dict(
        type='string', value=dict(type='Expression', value=SELECTION_EXPRESSION))
    return result


def manifest_pipeline(pipeline):
    result = copy.deepcopy(pipeline)
    props = result['properties']
    activities = props['activities']
    copies = [a for a in activities if a['name'].startswith('Upload_Carousel_Image_')]
    loops = [a for a in activities if a['name'] == 'Upload_Carousel_Images']
    if loops:
        if len(loops) != 1 or copies:
            raise ValueError('Mixed fixed and dynamic image contract')
        return normalize_selection_parameter(result)
    if not copies or activities[0]['name'] != 'Prepare_Or_Stage_Gallery':
        raise ValueError('Expected tested gallery publication flow')
    upload = copy.deepcopy(copies[0])
    upload['name'] = 'Upload_Carousel_Image'
    upload['dependsOn'] = []
    expression = dict(type='Expression', value='@item().name')
    for side in ('source', 'sink'):
        upload['typeProperties'][side]['datasetSettings']['typeProperties']['location']['fileName'] = copy.deepcopy(expression)
    upload['typeProperties']['sink']['datasetSettings']['typeProperties']['location']['folderPath'] = dict(type='Expression', value='@pipeline().parameters.CAROUSEL_FOLDER_PATH')
    loop = dict(name='Upload_Carousel_Images', type='ForEach',
        dependsOn=[dict(activity='Prepare_Or_Stage_Gallery', dependencyConditions=['Succeeded'])],
        typeProperties=dict(isSequential=True,
            items=dict(type='Expression', value="@json(activity('Prepare_Or_Stage_Gallery').output.result.exitValue).carouselImages"),
            activities=[upload]))
    names = {a['name'] for a in copies}
    remaining = [a for a in activities if a['name'] not in names]
    for action in remaining:
        for dependency in action.get('dependsOn', []):
            if dependency['activity'] in names:
                dependency['activity'] = loop['name']
    props['activities'] = [remaining[0], loop, *remaining[1:]]
    props['parameters']['EXPECTED_IMAGE_COUNT']['defaultValue'] = 0
    props['parameters']['GALLERY_IMAGES_JSON'] = dict(type='String', defaultValue='null')
    props['parameters']['CAROUSEL_FOLDER_PATH'] = dict(type='String', defaultValue='Power BI Gallery Dev')
    props['description'] = 'Manifest-driven gallery publication. One validated completed batch; ForEach copies selected PNGs before dated/latest HTML. TV producer unchanged.'
    return normalize_selection_parameter(result)
