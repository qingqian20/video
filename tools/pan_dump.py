import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_link import sync_profile, JS_CORE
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
  const g=async u=>{const r=await fetch(u,{headers:H,credentials:'include'});let j=null;try{j=await r.json()}catch(e){};return [r.status,j]};
  const qs=[
    '?parent_id=&page_size=5&_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url',
    '?space=&parent_id=&page_token=&limit=5&with_audit=true&with='+encodeURIComponent('["public_share_tag"]')+'&filters='+encodeURIComponent('{"phase":{"eq":"PHASE_TYPE_COMPLETE"},"trashed":{"eq":false}}')
  ];
  const res=[];
  for(const q of qs){
    const [s,j]=await g(B+'/files'+q);
    res.push({q:q.slice(0,80), status:s, count:(j&&j.files||[]).length, first:(j&&j.files||[])[0]||null,
              keys:j?Object.keys(j):null});
  }
  return res;
}
"""

prof = sync_profile()
with sync_playwright() as p:
    ctx = p.chromium.launch_persistent_context(user_data_dir=prof, channel="msedge", headless=True,
        args=["--disable-blink-features=AutomationControlled","--mute-audio"],
        viewport={"width":1280,"height":800})
    try:
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.goto("https://pan.xunlei.com/", wait_until="domcontentloaded", timeout=45000)
        page.wait_for_timeout(4000)
        print(json.dumps(page.evaluate(JS), ensure_ascii=False, indent=2)[:4000])
    finally:
        ctx.close()
