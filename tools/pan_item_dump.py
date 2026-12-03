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
  const [s0,j0]=await g(B+'/files?parent_id=&page_size=50&_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url');
  const V=/\.(mp4|mkv|ts|avi|mov|wmv)$/i;
  const f=(j0.files||[]).find(x=>x.kind==='drive#file'&&V.test(x.name||''));
  // 同时列出用户信息，确认账号
  const [sa,ja]=await g(B+'/about?space=&with_quotas=CREATE_OFFLINE_TASK_LIMIT');
  return {about_status:sa, about:ja, item:f};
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
        r = page.evaluate(JS)
        print("ABOUT:", json.dumps(r.get('about'), ensure_ascii=False)[:600])
        it = r.get('item') or {}
        print("\nITEM keys:", list(it.keys()))
        for k in ['id','name','kind','size','space','parent_id','user_id','phase','file_category',
                  'original_url','web_content_link','links','medias','reference_resource',
                  'reference_events','params','folder_type','mime_type','collection']:
            print(f"  {k} = {json.dumps(it.get(k), ensure_ascii=False)[:300]}")
    finally:
        ctx.close()
