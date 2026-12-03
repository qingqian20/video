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
  const g=async u=>{const r=await fetch(u,{headers:H,credentials:'include'});let j=null;try{j=await r.json()}catch(e){};return [r.status,j]};
  const V=/\.(mp4|mkv|ts|avi|mov|wmv)$/i;
  const base='?space=&parent_id=&page_token=&limit=20&with_audit=true&filters='+encodeURIComponent('{"phase":{"eq":"PHASE_TYPE_COMPLETE"},"trashed":{"eq":false}}');
  const variants=[
    ['url',        '&with='+encodeURIComponent('["url"]')],
    ['medias',     '&with='+encodeURIComponent('["medias"]')],
    ['tag+url',    '&with='+encodeURIComponent('["public_share_tag","url"]')],
    ['tag+medias', '&with='+encodeURIComponent('["public_share_tag","medias"]')],
    ['url+medias', '&with='+encodeURIComponent('["url","medias"]')],
    ['legacy_url', '&with=url'],
  ];
  const out=[];
  for(const [name,q] of variants){
    const [s,j]=await g(B+'/files'+base+q);
    const fs=(j&&j.files)||[];
    const f=fs.find(x=>x.kind==='drive#file'&&V.test(x.name||''));
    out.push({name,status:s,count:fs.length,
      has_wcl:!!(f&&f.web_content_link), wcl:(f&&f.web_content_link||'').slice(0,60),
      medias:(f&&(f.medias||[]).length)||0,
      media_url:(f&&f.medias&&f.medias[0]&&f.medias[0].link&&f.medias[0].link.url||'').slice(0,80),
      err:(j&&j.error)||''});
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
        for r in page.evaluate(JS):
            print(json.dumps(r, ensure_ascii=False))
    finally:
        ctx.close()
