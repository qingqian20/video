import json, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from browser_link import sync_profile
from playwright.sync_api import sync_playwright

JS = r"""
async () => {
  const CID='Xqp0kJBXWhwaTpB6';
  let cap=null,dev=null,rawDev=null;
  for(const k of Object.keys(localStorage)){
    if(k.startsWith('captcha_')){try{const v=JSON.parse(localStorage[k]); if(v&&v.token)cap=v.token;}catch(e){}}
    if(k==='deviceid'){rawDev=localStorage[k]; const m=/([a-fA-F0-9]{32})/.exec(localStorage[k].split(',')[0]); if(m)dev=m[1];}
  }
  const cr=JSON.parse(localStorage['credentials_'+CID]||'{}');
  const base={'Authorization':(cr.token_type||'Bearer')+' '+cr.access_token,'X-Captcha-Token':cap||'','X-Device-Id':dev||''};
  const B='https://api-pan.xunlei.com/drive/v1';
  const g=async (u,H)=>{const r=await fetch(u,{headers:H,credentials:'include'});let j=null;try{j=await r.json()}catch(e){};return [r.status,j]};
  const V=/\.(mp4|mkv|ts|avi|mov|wmv)$/i;
  const [_,j0]=await g(B+'/files?parent_id=&page_size=20&_magic=2021&space=&thumbnail_size=SIZE_LARGE&with=url', base);
  const f=(j0.files||[]).find(x=>x.kind==='drive#file'&&V.test(x.name||''));
  if(!f) return {err:'no video'};
  const fid=f.id;
  const tag=encodeURIComponent('["public_share_tag"]');
  const urls=[
    ['bare',        B+'/files/'+fid],
    ['space+thumb', B+'/files/'+fid+'?space=&thumbnail_size=SIZE_MEDIUM'],
    ['thumb+with',  B+'/files/'+fid+'?space=&thumbnail_size=SIZE_MEDIUM&with='+tag],
    ['with+play',   B+'/files/'+fid+'?space=&thumbnail_size=SIZE_MEDIUM&with='+tag+'&usage=PLAY'],
    ['audit',       B+'/files/'+fid+'?space=&thumbnail_size=SIZE_MEDIUM&with_audit=true&with='+tag],
  ];
  const hdrs=[
    ['base', {}],
    ['+cid',  {'X-Client-Id':CID}],
    ['+cv',   {'X-Client-Id':CID,'X-Client-Version':'1.0.0'}],
    ['+rawdev',{'X-Device-Id':(rawDev||'').split(',')[0]}],
    ['+acc',  {'X-Client-Id':CID,'Accept':'application/json'}],
  ];
  const out=[];
  for(const [un,u] of urls){
    for(const [hn,extra] of hdrs){
      const H=Object.assign({},base,extra);
      const [s,j]=await g(u,H);
      const nm=((j&&j.medias)||[]).length;
      out.push([un,hn,s,(j&&j.error)||'ok',nm].join(' | '));
      if(s===200){
        out.push('  >>> MEDIAS '+JSON.stringify((j.medias||[]).map(m=>({n:m.media_name||m.name,u:(m.link&&m.link.url||'').slice(0,90)}))));
        return out;
      }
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
        r=page.evaluate(JS)
        print(json.dumps(r, ensure_ascii=False)[:400] if isinstance(r,dict) else "\n".join(r))
    finally:
        ctx.close()
