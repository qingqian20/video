import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_link import sync_profile
from playwright.sync_api import sync_playwright

JS = r"""
async () => {
  const out={};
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

  // 找一个视频
  const [s0,j0]=await g(B+'/files?parent_id=&page_size=50&_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url');
  const V=/\.(mp4|mkv|ts|avi|mov|wmv)$/i;
  let f=(j0.files||[]).find(x=>x.kind==='drive#file'&&V.test(x.name||''));
  out.list_status=s0; out.list_count=(j0.files||[]).length;
  if(!f){out.err='根目录无视频';return out;}
  out.pick={id:f.id,name:f.name,space:f.space,size:f.size,parent_id:f.parent_id,phase:f.phase};
  out.has_medias_in_list=(f.medias||[]).length;
  out.web_content_link=(f.web_content_link||'').slice(0,80);

  const tag=encodeURIComponent('["public_share_tag"]');
  const tried=[];
  const spaces=['', f.space, 'SPACE_SAFE', 'SPACE_NORMAL'];
  for(const sp of spaces){
    for(const usage of ['&usage=PLAY','']){
      const u=B+'/files/'+encodeURIComponent(f.id)+'?space='+sp+'&thumbnail_size=SIZE_MEDIUM&with='+tag+usage;
      const [s,j]=await g(u);
      const nm=((j&&j.medias)||[]).length;
      tried.push({space:sp||'(empty)',usage:usage? 'PLAY':'-',status:s,medias:nm,
                  err:(j&&j.error)||''});
      if(s===200&&nm>0){
        out.hit={space:sp||'(empty)',usage:usage?'PLAY':'-'};
        out.medias=(j.medias||[]).map(m=>({name:m.media_name||m.name,url:m.link&&m.link.url,
          is_origin:!!m.is_origin,w:m.width,h:m.height}));
        out.web_content_link=(j.web_content_link||'').slice(0,120);
        return out;
      }
    }
  }
  out.tried=tried;
  return out;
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
        print(json.dumps(page.evaluate(JS), ensure_ascii=False, indent=2)[:5000])
    finally:
        ctx.close()
