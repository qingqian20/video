import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_link import sync_profile
from playwright.sync_api import sync_playwright

JS = r"""
async () => {
  const CID='Xqp0kJBXWhwaTpB6';
  let cap=null,dev=null;
  for(const k of Object.keys(localStorage)){
    if(k.startsWith('captcha_')){try{const v=JSON.parse(localStorage[k]); if(v&&v.token)cap=v.token;}catch(e){}}
    if(k==='deviceid'){const m=/([a-fA-F0-9]{32})/.exec(localStorage[k].split(',')[0]); if(m)dev=m[1];}
  }
  const cr=JSON.parse(localStorage['credentials_'+CID]||'{}');
  const H={'Authorization':(cr.token_type||'Bearer')+' '+cr.access_token,'X-Captcha-Token':cap||'','X-Device-Id':dev||''};
  const B='https://api-pan.xunlei.com/drive/v1';
  const g=async u=>{try{const r=await fetch(u,{headers:H,credentials:'include'});let j=null;try{j=await r.json()}catch(e){};return [r.status,j]}catch(e){return [-1,{e:String(e.message)}]}};
  const out=[];
  const [s0,j0]=await g(B+'/files?parent_id=&usage=DISPLAY&page_size=50&with_audit=true&filters='+encodeURIComponent('{"phase":{"eq":"PHASE_TYPE_COMPLETE"},"trashed":{"eq":false}}'));
  out.push(['list',s0,(j0.files||[]).length]);
  const folders=(j0.files||[]).filter(x=>x.kind!=='drive#file');
  const videos=(j0.files||[]).filter(x=>x.kind==='drive#file');
  const targets=[];
  if(folders[0]) targets.push(['folder',folders[0].id,folders[0].name,folders[0].space]);
  if(videos[0]) targets.push(['video',videos[0].id,videos[0].name,videos[0].space]);
  for(const [kind,id,name,sp] of targets){
    for(const q of ['?space=&thumbnail_size=SIZE_MEDIUM', '?space='+encodeURIComponent(sp||'')+'&thumbnail_size=SIZE_MEDIUM',
                    '?space='+encodeURIComponent(sp||'')+'&thumbnail_size=SIZE_MEDIUM&with='+encodeURIComponent('["public_share_tag"]')+'&usage=PLAY',
                    '?space=&usage=PLAY']){
      const [s,j]=await g(B+'/files/'+id+q);
      out.push([kind, (name||'').slice(0,14), q.slice(0,46), s, (j&&j.error)||'ok',
                ((j&&j.medias)||[]).length,
                (j&&j.medias&&j.medias[0]&&j.medias[0].link&&j.medias[0].link.url||'').slice(0,70)]);
      if(s===200 && ((j.medias||[]).length)) break;
    }
  }
  return out;
}
"""

prof = sync_profile()
with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=prof, channel="msedge", headless=True,
        args=["--disable-blink-features=AutomationControlled"], viewport={"width":1280,"height":800})
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://pan.xunlei.com/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        for row in page.evaluate(JS):
            print(" | ".join(str(x) for x in row))
    finally:
        ctx.close()
