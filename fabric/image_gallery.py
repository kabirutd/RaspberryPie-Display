"""Build a private, self-contained gallery from one completed TV export batch.

No Power BI exports, piSignage calls, email, permissions, schedules, or source writes.
The caller supplies a read-only store with read_json/read_bytes methods.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo


def validate_batch(store, *, batch_id="", environment="prod", expected_count=6):
    if not batch_id:
        pointer = store.read_json("latest.json")
        batch_id = pointer.get("runId", "")
        if (pointer.get("manifestPath") != f"runs/{batch_id}/manifest.json" or
                pointer.get("successPath") != f"runs/{batch_id}/_SUCCESS.json"):
            raise ValueError("Latest pointer paths do not match its batch")
    if not isinstance(batch_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", batch_id):
        raise ValueError("Invalid batch ID")
    prefix = f"runs/{batch_id}"
    manifest = store.read_json(prefix + "/manifest.json")
    marker = store.read_json(prefix + "/_SUCCESS.json")
    if any(x.get("runId") != batch_id or x.get("status") != "Succeeded" for x in (manifest, marker)):
        raise ValueError("Batch is not complete")
    if manifest.get("environment") != environment:
        raise ValueError("Source environment mismatch")
    stamp = datetime.fromisoformat(manifest["exportedAtUtc"].replace("Z", "+00:00"))
    if stamp.tzinfo is None or stamp > datetime.now(timezone.utc):
        raise ValueError("Invalid export time")
    entries = manifest.get("images", [])
    if not isinstance(entries, list) or not 1 <= len(entries) <= 200:
        raise ValueError("Unexpected image count")
    if expected_count and len(entries) != expected_count:
        raise ValueError("Unexpected image count")
    from PIL import Image
    seen, images = set(), []
    for entry in sorted(entries, key=lambda x: (int(x["order"]), x["imageName"].lower())):
        name = entry["imageName"]
        if (not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.png", name) or
                name.lower() in seen or entry.get("relativePath") != prefix + "/images/" + name):
            raise ValueError("Invalid, duplicated, or escaping image path")
        seen.add(name.lower())
        payload = store.read_bytes(entry["relativePath"])
        if (not 0 < len(payload) <= 50 * 1024 * 1024 or len(payload) != int(entry["bytes"]) or
                hashlib.sha256(payload).hexdigest() != entry["sha256"]):
            raise ValueError("Image hash or size mismatch: " + name)
        with Image.open(io.BytesIO(payload)) as image:
            if image.format != "PNG" or image.size != (int(entry["width"]), int(entry["height"])):
                raise ValueError("Invalid PNG or dimensions")
            image.verify()
        images.append({**entry, "payload": payload})
    return manifest, images


TITLES = {
    "warehouse-kpi.png": "Warehouse KPI overview",
    "warehouse-daily-snapshot.png": "Warehouse daily snapshot",
    "otd-new-assembly.png": "OTD | New Assembly | Lewisville",
    "otd-dist-products.png": "OTD | Distributed Products | Lewisville",
    "otd-fc-service.png": "OTD | FC Service | All plants",
    "otd-eps.png": "OTD | EPS",
}


DEFAULT_GALLERY_TITLE = 'Power BI Report Snapshots — Operations'


def render_gallery(manifest, images, *, slide_seconds=20, warning_hours=36,
                   gallery_title=DEFAULT_GALLERY_TITLE):
    if (not isinstance(gallery_title, str) or not 1 <= len(gallery_title.strip()) <= 160
            or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in gallery_title)):
        raise ValueError('Gallery title must be a short single line')
    gallery_title = gallery_title.strip()
    if not 1 <= int(slide_seconds) <= 300 or not 1 <= int(warning_hours) <= 720:
        raise ValueError("Invalid interval or age warning")
    slides = []
    for image in images:
        slides.append({"title": TITLES.get(image["imageName"].lower(), image["imageName"]),
                       "name": image["imageName"],
                       "src": "data:image/png;base64," + base64.b64encode(image["payload"]).decode("ascii")})
    # JSON data cannot terminate its enclosing script element, even for hostile metadata.
    data = json.dumps({"galleryTitle": gallery_title, "slides": slides, "batch": manifest["runId"],
                       "generated": manifest["exportedAtUtc"], "freshness": manifest.get("freshness", {}),
                       "seconds": int(slide_seconds), "warningHours": int(warning_hours),
                       "snapshotProfile": manifest.get('snapshotProfile')}, ensure_ascii=True)
    data = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    central = datetime.fromisoformat(manifest["exportedAtUtc"].replace("Z", "+00:00")).astimezone(ZoneInfo("America/Chicago"))
    profile = manifest.get('snapshotProfile')
    if profile is not None:
        from snapshot_profiles import validate_embedded_profile
        profile = validate_embedded_profile(profile, title=gallery_title)
    values = {'__GALLERY_TITLE__': html.escape(gallery_title),
              '__SCOPE__': '<p>' + html.escape(profile['scope']) + '</p>' if profile else '',
              '__GENERATED__': html.escape(central.strftime("%B %d, %Y %I:%M %p %Z")), '__DATA__': data}
    return re.sub(r'__GALLERY_TITLE__|__GENERATED__|__DATA__|__SCOPE__', lambda m: values[m.group()], TEMPLATE)


TEMPLATE = r'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; img-src data:; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'none'; object-src 'none'; base-uri 'none'; form-action 'none'">
<title>__GALLERY_TITLE__</title><style>

:root{color-scheme:dark;font-family:Segoe UI,system-ui,sans-serif;background:#071625;color:#eaf2fa}
*{box-sizing:border-box}body{margin:0;height:100vh;height:100dvh;display:flex;flex-direction:column;overflow:hidden}
header{flex:none;display:flex;align-items:center;justify-content:space-between;gap:6px 12px;flex-wrap:wrap;padding:6px 10px;background:#10283c}
h1{font-size:1rem;line-height:1.2;margin:0;overflow-wrap:anywhere}header p{font-size:.72rem;margin:0;color:#c7d6e5}
main{flex:1;min-height:0;max-width:1800px;width:100%;margin:auto;padding:5px 10px;display:flex;flex-direction:column;gap:5px}
button,select{font:inherit;font-size:.78rem;min-height:30px;padding:4px 8px;border:1px solid #718ba0;border-radius:5px;background:#17394f;color:white;cursor:pointer}
button:hover{background:#21526e}button:focus-visible,select:focus-visible{outline:2px solid #65dcdb;outline-offset:2px}
.toolbar{flex:none;display:flex;align-items:center;gap:5px;flex-wrap:wrap}.toolbar label{display:flex;gap:4px;align-items:center;font-size:.78rem}#select{max-width:min(100%,340px)}#position{font-size:.78rem;min-width:38px}
#thumbs{flex:none;display:flex;gap:6px;overflow-x:auto;overscroll-behavior-x:contain;scroll-snap-type:x proximity;padding:3px 3px 5px}
#thumbs button{flex:0 0 106px;min-width:0;padding:3px 4px;background:#10283c;scroll-snap-align:start}
#thumbs img{display:block;width:100%;height:40px;object-fit:contain;background:#000}
#thumbs span{display:block;font-size:.65rem;font-weight:600;line-height:1.1;height:2.2em;overflow:hidden;padding-top:2px}
#thumbs [aria-current=true]{outline:2px solid #65dcdb;background:#21526e}
#stage{flex:1;min-height:0;position:relative;background:#000;border:1px solid #304e65;border-radius:6px;display:flex;align-items:center;justify-content:center;overflow:hidden}
#slide{display:block;width:100%;height:100%;max-width:100%;max-height:100%;object-fit:contain}
#stage.zoom{overflow:auto;display:block}#stage.zoom #slide{max-width:none;max-height:none;width:auto;height:auto}
#stage:fullscreen,#stage.expanded{width:100vw;height:100vh;border:0;border-radius:0;display:flex}
#stage:fullscreen #slide,#stage.expanded #slide{max-height:100vh}
#stage.expanded{position:fixed;inset:0;z-index:20}#closeExpanded{position:absolute;right:10px;top:10px;z-index:21}
#notice{flex:none;padding:5px 8px;border:1px solid #bb9023;background:#3e3218;color:#ffe4a0;border-radius:5px;font-size:.78rem}#notice[hidden]{display:none}
#info{flex:none;color:#b8cbdc;font-size:.7rem}#info[open]{max-height:30vh;overflow:auto}#info p{margin:5px 0}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:.7rem}
.sr-only{position:absolute;width:1px;height:1px;padding:0;margin:-1px;overflow:hidden;clip:rect(0,0,0,0);white-space:nowrap;border:0}
@media(max-width:600px){header{padding:5px 7px}h1{font-size:.85rem}main{padding:4px 6px}.toolbar{gap:4px}#thumbs button{flex-basis:92px}#thumbs img{height:34px}#select{max-width:230px}}
</style></head><body><header><h1>__GALLERY_TITLE__</h1><p>Generated __GENERATED__</p></header><main>
<nav id="thumbs" aria-label="Report thumbnails"></nav>
<div id="notice" role="status" hidden></div>
<div class="toolbar"><button id="prev" aria-label="Previous image">← Previous</button><button id="next" aria-label="Next image">Next →</button><span id="position" aria-live="polite"></span><button id="play" aria-pressed="false">Play</button><label>Interval <select id="seconds"><option value="5">5 sec</option><option value="10">10 sec</option><option value="20">20 sec</option><option value="30">30 sec</option><option value="60">60 sec</option></select></label><button id="full">Full screen</button><button id="zoom" aria-pressed="false">Actual size</button><label>Report <select id="select" aria-label="Choose report"></select></label></div>
<h2 id="title" class="sr-only" aria-live="polite"></h2><section id="stage" aria-label="Report image"><button id="closeExpanded" hidden>Exit expanded view</button><img id="slide" alt=""></section><details id="info"><summary>Snapshot details and freshness</summary>__SCOPE__<p>Static images: slide navigation does not refresh report data. This downloaded copy contains the report images.</p><p id="statusSummary"></p><pre id="evidence"></pre><p>Not a live Power BI report. Share this file only with people approved to see every included image. Escape exits expanded view; left/right arrows navigate.</p></details><noscript>Enable JavaScript in your browser to use this local slider. No network connection or sign-in is required after download.</noscript></main>
<script id="gallery-data" type="application/json">__DATA__</script><script>
'use strict';
const D=JSON.parse(document.getElementById('gallery-data').textContent), $=id=>document.getElementById(id);
let index=0,timer=null,imageError=false;
function stop(){clearInterval(timer);timer=null;$('play').textContent='Play';$('play').setAttribute('aria-pressed','false');}
function show(i){index=(i+D.slides.length)%D.slides.length;const s=D.slides[index];$('slide').src=s.src;$('slide').alt=s.title;$('title').textContent=s.title;$('position').textContent=(index+1)+' / '+D.slides.length;$('select').value=String(index);[...$('thumbs').children].forEach((b,n)=>b.setAttribute('aria-current',String(n===index)));}
function manual(i){stop();show(i);}
D.slides.forEach((s,n)=>{let o=document.createElement('option');o.value=n;o.textContent=s.title;$('select').append(o);let b=document.createElement('button'),im=document.createElement('img'),t=document.createElement('span');im.src=s.src;im.alt='';t.textContent=s.title;b.append(im,t);b.setAttribute('aria-label','Show '+s.title);b.title=s.title;b.onclick=()=>manual(n);$('thumbs').append(b);});
if(![...$('seconds').options].some(o=>o.value===String(D.seconds))){let o=document.createElement('option');o.value=D.seconds;o.textContent=D.seconds+' sec';$('seconds').append(o);}$('seconds').value=String(D.seconds);
$('prev').onclick=()=>manual(index-1);$('next').onclick=()=>manual(index+1);$('select').onchange=()=>manual(Number($('select').value));$('play').onclick=()=>{if(timer){stop();return;}timer=setInterval(()=>show(index+1),Number($('seconds').value)*1000);$('play').textContent='Pause';$('play').setAttribute('aria-pressed','true');};$('seconds').onchange=stop;
$('zoom').onclick=()=>{let on=$('stage').classList.toggle('zoom');$('zoom').setAttribute('aria-pressed',String(on));$('zoom').textContent=on?'Fit image':'Actual size';};
function collapse(){$('stage').classList.remove('expanded');$('closeExpanded').hidden=true;}
$('full').onclick=async()=>{if(document.fullscreenElement){await document.exitFullscreen();return;}try{await $('stage').requestFullscreen();}catch(e){$('stage').classList.add('expanded');$('closeExpanded').hidden=false;}};$('closeExpanded').onclick=collapse;
document.addEventListener('keydown',e=>{if(e.key==='Escape')collapse();if(['SELECT','INPUT','TEXTAREA'].includes(document.activeElement.tagName))return;if(e.key==='ArrowLeft'){e.preventDefault();manual(index-1);}if(e.key==='ArrowRight'){e.preventDefault();manual(index+1);}});document.addEventListener('visibilitychange',()=>{if(document.hidden)stop();});
$('evidence').textContent=JSON.stringify({batchId:D.batch,exportedAtUtc:D.generated,freshness:D.freshness},null,2);
function status(){let age=(Date.now()-Date.parse(D.generated))/3600000;const checks=[...(D.freshness.beforeExport||[]),...(D.freshness.beforePublication||[])];let warnings=[];if(age>D.warningHours)warnings.push('This image batch is '+Math.floor(age)+' hours old.');if(!checks.length)warnings.push('No source freshness checks were recorded in this batch.');else if(checks.some(c=>c.passed!==true))warnings.push('The batch contains a source freshness warning or approved fallback. Review the evidence below.');const flat=JSON.stringify(D.freshness);if(/override|CompletedWithStaleData/i.test(flat))warnings.push('Review recorded override/fallback information before treating the data as current.');if(imageError)warnings.unshift('Image could not be decoded. Keep the previous known-good gallery and rebuild this batch.');const message=warnings.length?warnings.join(' '):'Export evidence is included below. Generated time is not the source data date. This copy does not update automatically.';$('notice').textContent=message;$('notice').hidden=!warnings.length;$('statusSummary').textContent=message;}
$('slide').onerror=()=>{imageError=true;status();stop();};$('slide').onload=()=>{imageError=false;status();};
show(0);status();setInterval(status,60000);
</script></body></html>'''
