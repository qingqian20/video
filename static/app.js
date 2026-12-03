/* Video Hub 前端脚本
   纯静态文件，无构建步骤：改完保存 + 浏览器刷新即生效。
   由 static/index.html 末尾的 <script src> 引用（位置与原先内联脚本一致，
   保持「DOM 已就绪后才执行」的原有时机，因此不用 defer）。 */
const PAGE_SIZE=60;
const S={items:[],tags:[],sel:null,picked:new Set(),page:1,src:'',st:'',
 filter:{actor:'',studio:'',series:'',genre:'',folder:'',group:''},groups:[],merged:true};
// 同番号多影片：后端算好 code_norm，前端只做分组与展示，不重复解析脏前缀文件名。
function codeKey(v){return v.code_norm||''}
function groupByCode(items){const m=new Map();for(const v of items){const k=codeKey(v);if(!k){m.set('__v_'+v.vid,[v]);continue}if(!m.has(k))m.set(k,[]);m.get(k).push(v)}return m}
// 判断一组同番号影片是"不同片段"还是"含疑似重复"（体积相同视为重复源文件）
function kindOf(list){if(list.length<2)return '';const sizes=list.map(v=>v.size||0).filter(Boolean);const hasDup=sizes.some(s=>sizes.filter(x=>x===s).length>1);return hasDup?'含重复':(list.length+' 片段')}
const $=s=>document.querySelector(s);
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
// 无 TMDB 海报时，仅本地条目请求后端抽帧缩略图；网盘条目保持首字母占位、不发请求。
function thumbSrc(v){return v.scrape?.poster||'/api/thumbnail/'+encodeURIComponent(v.vid);}
// 横幅/缩略图视图优先用横版封面 banner_url；没有则用竖版海报 poster 兜底
function viewSrc(v){const b=v.scrape?.banner_url;if((S.view==='banner'||S.view==='thumb')&&b)return b;return thumbSrc(v);}
function imgErr(el){el.style.display='none';const ini=el.dataset.initial||'';if(!el.parentNode.querySelector('.ph')){const s=document.createElement('span');s.className='ph';s.textContent=ini;el.parentNode.appendChild(s)}}
/* 剧照是外链（DMM 图床偶发 ERR_CONNECTION_CLOSED）。原来 onerror 直接 display:none
   把整格藏掉——版面突然缺一块，用户也不知道是加载失败还是本来就没有。
   现在保留 16:9 的占位格并标出「图片加载失败」，版面和张数都对得上。 */
function galleryErr(el){const a=el.parentNode;if(!a||a.dataset.failed)return;
 a.dataset.failed='1';el.remove();
 const s=document.createElement('span');s.className='gal-fail';s.textContent='图片加载失败';
 a.appendChild(s)}
function toast(msg,bad){const d=document.createElement('div');d.className='tst'+(bad?' bad':'');d.textContent=msg;$('#toast').appendChild(d);setTimeout(()=>d.remove(),4200)}
async function api(path,opt){const r=await fetch(path,opt);return r.json()}
let tmr;function debounceLoad(){clearTimeout(tmr);tmr=setTimeout(load,280)}
async function loadStats(){const r=await api('/api/stats');if(!r.ok)return;
 S.statsTotal=r.total;
 $('#stats').innerHTML=`共 <b>${r.total}</b> 条 · 本地 <b>${r.by_source.local||0}</b> · 网盘 <b>${r.by_source.xunlei||0}</b> · 待刮削 <b>${r.pending}</b>`;
 // 来源分组按钮带上数量，点了有数可对
 const set=(id,v)=>{const el=$(id);if(el)el.textContent=v};
 set('#srcn',r.total);set('#srcn_local',r.by_source.local||0);set('#srcn_xunlei',r.by_source.xunlei||0);
 // 左栏「全部 N」也吃这个全库数，跟 stats 同步刷新（它在 load() 之后才回来）
 syncGenAll()}
// 「影片」标题旁的结果计数：显示当前筛选命中数，与全库总数区分开。
// 原来这个位置一直是空的，用户筛完只能看分页器才知道命中多少。
function setFilmCount(shown,total){
 const el=$('#film_cnt');if(!el)return;
 el.textContent = (shown===total) ? `${total} 部` : `${shown} / ${total} 部`;
 el.title = (shown===total) ? `全部 ${total} 部` : `当前筛选命中 ${shown} 部，全库 ${total} 部`;
}
const SKIP_TAG_TYPES=new Set(['状态']); // 状态的四标签（在看/已看/想看/收藏）不再展示
/* 当前筛选摘要：把 S 里所有非默认条件收集成 chip，叠加状态一眼可见。
   与 setSt/setSrc/setGroup/toggleTag/facetChg 解耦——它们只改状态 + load()，
   这里统一从状态反推显示，避免漏掉任何入口（包括从详情页 filterBy 进来的条件）。 */
const FILTER_LABELS={status:'状态',source:'来源',group:'分组',genre:'类别',actor:'演员',studio:'片商',series:'系列',folder:'文件夹',tag:'标签'};
const STATUS_LABELS={scraped:'已刮削',parsed:'未刮削'};
const SOURCE_LABELS={local:'本地',xunlei:'网盘'};
function currentFilters(){
  const out=[];
  if(S.st)out.push({key:'status',val:S.st,label:STATUS_LABELS[S.st]||S.st});
  if(S.src)out.push({key:'source',val:S.src,label:SOURCE_LABELS[S.src]||S.src});
  for(const k of ['group','genre','actor','studio','series','folder']){
    const v=(S.filter||{})[k];
    if(v)out.push({key:k,val:v,label:String(v)});
  }
  for(const id of S.picked){
    const t=S.tags.find(x=>x.id===id);
    out.push({key:'tag',val:id,label:t?t.name:('标签#'+id)});
  }
  return out;
}
function renderFilterSummary(){
  const box=$('#filter_summary');if(!box)return;
  const list=currentFilters();
  S.filterChips=list;   // 存一份，chip 的 onclick 只传下标：值里带引号/反斜杠/& 也不会拼坏 JS
  box.hidden=list.length===0;
  box.innerHTML=list.length?(
    '<span class="fs-label">当前筛选</span>'+
    list.map((f,i)=>`<span class="fs-chip"><span class="fs-val">${esc(FILTER_LABELS[f.key]+'：'+f.label)}</span><button class="fs-x" title="移除「${esc(FILTER_LABELS[f.key]+'：'+f.label)}」" aria-label="移除筛选 ${esc(FILTER_LABELS[f.key]+'：'+f.label)}" onclick="removeFilterByIndex(${i})">×</button></span>`).join('')+
    '<button class="fs-clear" onclick="clearAllFilters()" title="清除全部筛选条件（不改变搜索词和排序）">清除全部筛选</button>'
  ):'';
}
function removeFilterByIndex(i){const f=(S.filterChips||[])[i];if(f)removeFilter(f.key,f.val)}
// 单个移除：按 key 精确清状态，并同步侧栏/顶栏按钮高亮，再重新加载。
function removeFilter(key,val){
  if(key==='status'){
    S.st='';
    document.querySelectorAll('#stgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===''));
  }else if(key==='source'){
    S.src='';
    document.querySelectorAll('#srcgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===''));
  }else if(key==='tag'){
    S.picked.delete(Number(val));
    loadTags();
  }else if(key in S.filter){
    S.filter[key]='';
    loadFacets();  // 重建分组/类别按钮，让高亮也跟着复位
  }
  load();
}
// 一键清除全部筛选：保留搜索词 q 和排序（它们不是筛选条件）。
function clearAllFilters(){
  S.st='';S.src='';S.picked.clear();
  S.filter={actor:'',studio:'',series:'',genre:'',folder:'',group:''};
  document.querySelectorAll('#stgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===''));
  document.querySelectorAll('#srcgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===''));
  loadTags();loadFacets();load();
}
// 顶部标签筛选栏只保留这些标签；S.tags 本身不过滤，详情页打标仍可用全部标签
const TAGBAR_ONLY=new Set(['LTX']);
async function loadTags(){const r=await api('/api/tags');S.tags=(r.items||[]).filter(t=>!SKIP_TAG_TYPES.has(t.type));const g={};S.tags.filter(t=>TAGBAR_ONLY.has(t.name)).forEach(t=>(g[t.type]=g[t.type]||[]).push(t));
 $('#tagbar').innerHTML=Object.entries(g).map(([type,list])=>`<div class="taggroup"><span>${esc(type)}</span>${list.map(t=>`<button class="chip ${S.picked.has(t.id)?'on':''}" style="${S.picked.has(t.id)?'background:'+esc(t.color):''}" onclick="toggleTag(${t.id})">${esc(t.name)}</button>`).join('')}</div>`).join('')||'<span style="color:var(--muted);font-size:12px">暂无标签</span>'}
function toggleTag(id){S.picked.has(id)?S.picked.delete(id):S.picked.add(id);loadTags();load()}
// 顶栏来源 / 处理状态分组筛选：单选高亮，跳回影片页让过滤结果立刻可见
function setSrc(btn){S.src=btn.dataset.v;document.querySelectorAll('#srcgrp button').forEach(b=>b.classList.toggle('on',b===btn));showView('lib_films');load()}
function setSt(btn){S.st=btn.dataset.v;document.querySelectorAll('#stgrp button').forEach(b=>b.classList.toggle('on',b===btn));showView('lib_films');load()}
async function load(){renderFilterSummary();const p=new URLSearchParams({q:$('#q').value,source:S.src,status:S.st,tags:[...S.picked].join(','),sort:$('#sort')?.value||'created',limit:2000,...S.filter});
 const r=await api('/api/videos?'+p);S.items=r.items||[];S.page=1;render();loadStats()}// 从 演员/系列/番号/文件 页点进来：清掉旧筛选再设新值（互相覆盖，不叠加），跳回影片页加载
function filterBy(key,val){S.filter={actor:'',studio:'',series:'',genre:'',folder:'',group:''};S.filter[key]=val;showView('lib_films');loadFacets();load()}
// facet：状态/分组平铺 + 类别左列 + 演员/片商/系列下拉（可展开层级）
async function loadFacets(){const r=await api('/api/facets');if(!r.ok)return;S.facets=r;
 // 自定义文件夹分组：平铺在左侧，默认「全部」
 const gr=await api('/api/folder_groups').catch(()=>({items:[]}));S.groups=gr.items||[];
 $('#fgroupbox').innerHTML=`<button data-v="" class="chip ${S.filter.group?'':'on'}" onclick="setGroup(this)">全部</button>`+S.groups.map(g=>`<button data-v="${esc(g.name)}" class="chip ${S.filter.group===g.name?'on':''}" onclick="setGroup(this)">${esc(g.name)} <em>${g.count}</em></button>`).join('');
 // 类别：左侧展开一列（仿演员页），默认「全部」。
 // 269 项铺一列要翻 8925px，所以加搜索框；只渲染匹配项，避免一次性塞 269 个节点。
 renderGenres();
 // 演员/片商/系列仍用下拉（原筛选能力保留）
 const sel=(key,label,list,zh)=>`<select id="f_${key}" onchange="facetChg('${key}',this.value)" title="按${label}筛选"><option value="">${label}（全部）</option>${(list||[]).slice(0,800).map(x=>`<option value="${esc(x.name)}" ${S.filter[key]===x.name?'selected':''}>${esc(zh?(x.name_zh||x.name):x.name)}（${x.count}）</option>`).join('')}</select>`;
 $('#facets').innerHTML=sel('actor','演员',r.actors)+sel('studio','片商',r.studios)+sel('series','系列',r.series,true)}
// 类别列表渲染：S.genQ 是搜索词。当前选中的类别始终置顶，滚动后也能看到自己在筛什么。
function renderGenres(){ const all=(S.facets?.genres||[]);
 const q=(S.genQ||'').trim().toLowerCase();
 const hit=q?all.filter(x=>String(x.name).toLowerCase().includes(q)):all;
 const total=all.length;
 const cntEl=$('#gen_cnt');if(cntEl)cntEl.textContent=q?`${hit.length}/${total}`:'';
 const cur=S.filter.genre;
 const pinned=cur&&!hit.some(x=>x.name===cur)?all.find(x=>x.name===cur):null;
 const list=(pinned?[pinned,...hit]:hit).slice(0,800);
 const box=$('#gen_box');
 if(!box)return;
 box.innerHTML=`<button data-v="" class="gitem ${cur?'':'on'}" onclick="setGenre(this)" title="清空类别筛选（${genAllCount()} 部 = 全库，不受其它筛选影响）">全部 <em>${genAllCount()}</em></button>`
  +list.map(x=>`<button data-v="${esc(x.name)}" class="gitem ${cur===x.name?'on':''}" onclick="setGenre(this)" title="${esc(x.name)}">${esc(x.name_zh||x.name)} <em>${x.count}</em></button>`).join('')
  +(q&&!hit.length?`<div class="hint" style="padding:8px 9px">没有匹配「${esc(q)}」的类别</div>`:'');
}
/* 左栏「全部 N」的口径：和它下面每个类别（単体作品 627 / 独占配信 477…）一样，
   都是**全库**计数，不是当前筛选命中数。
   原来这里写的是 S.items.length（当前命中数）——于是搜索 JUL 后左栏「全部 1464」
   与标题「12 / 1464 部」同屏打架，且它只在 renderGenres 时快照，之后一直不更新。
   改用 statsTotal（/api/stats 的全库总数），与相邻类别的口径一致，也永远不陈旧。 */
function genAllCount(){return S.statsTotal??S.items.length}
function syncGenAll(){const em=document.querySelector('#gen_box .gitem[data-v=""] em');if(em)em.textContent=genAllCount()}
function filterGenres(v){S.genQ=v;renderGenres()}
// 侧栏折叠：状态存 localStorage，刷新后保持
function syncSideBtn(){
 const w=document.querySelector('#v-lib_films .swrap');
 const b=$('#sideToggle');
 if(!w||!b)return;
 const hidden=w.classList.contains('side-hidden');
 b.classList.toggle('on',!hidden);
 b.textContent=hidden?'⇥ 展开筛选':'⇤ 收起筛选';
 b.title=hidden?'展开左侧筛选栏':'收起左侧筛选栏';
}
function toggleSide(){
 const w=document.querySelector('#v-lib_films .swrap');
 if(!w)return;
 const hide=!w.classList.contains('side-hidden');
 w.classList.toggle('side-hidden',hide);
 localStorage.setItem('vh_side_hidden',hide?'1':'0');
 syncSideBtn();
}
/* 窄屏（≤900）默认收起影片页筛选栏：264px 在 900 视口上占 29%，海报区只剩 2 列。
   用户显式点过「展开筛选」才尊重他的选择（vh_side_hidden 记 '0'）；
   没记过（null）时按视口宽度决定——窄屏收起、宽屏展开。 */
(function initSide(){
 const saved=localStorage.getItem('vh_side_hidden');
 const wantHide=saved===null?(window.innerWidth<=900):saved==='1';
 if(wantHide){
  const w=document.querySelector('#v-lib_films .swrap');
  if(w)w.classList.add('side-hidden');
 }
 syncSideBtn();
})();
/* 演员/文件/系列/番号四页的左侧筛选栏展开/收回：与影片页同款按钮，
   每页独立记忆（vh_side_<page>），收起后 .swrap.side-hidden>.sside 隐藏、主区变宽。 */
const SUBPAGES=['actors','files','series','codes'];
function syncSubSideBtn(page){
  const w=document.querySelector(`#v-lib_${page} .swrap`);
  const b=document.querySelector(`.side-toggle[data-page="${page}"]`);
  if(!w||!b)return;
  const hidden=w.classList.contains('side-hidden');
  b.classList.toggle('on',!hidden);
  b.textContent=hidden?'⇥ 展开筛选':'⇤ 收起筛选';
  b.title=hidden?'展开左侧筛选栏':'收起左侧筛选栏';
}
function toggleSubSide(page){
  const w=document.querySelector(`#v-lib_${page} .swrap`);
  if(!w)return;
  const hide=!w.classList.contains('side-hidden');
  w.classList.toggle('side-hidden',hide);
  localStorage.setItem(`vh_side_${page}`,hide?'1':'0');
  syncSubSideBtn(page);
}
SUBPAGES.forEach(page=>{
  const saved=localStorage.getItem(`vh_side_${page}`);
  if(saved==='1'){
    const w=document.querySelector(`#v-lib_${page} .swrap`);
    if(w)w.classList.add('side-hidden');
  }
  syncSubSideBtn(page);
});
function setGroup(btn){S.filter.group=btn.dataset.v;document.querySelectorAll('#fgroupbox button').forEach(b=>b.classList.toggle('on',b===btn));load()}
function setGenre(btn){S.filter.genre=btn.dataset.v;document.querySelectorAll('#gen_box button').forEach(b=>b.classList.toggle('on',b===btn));load()}
function facetChg(key,val){S.filter[key]=val;load()}/* 文件夹树：facets.folders 是全路径（反斜杠），客户端拆层级聚合；
   父节点计数含子孙，展开任意层级；onPick 决定点名字的行为
   （facet 树=设筛选，文件树=右侧列出该目录视频）。 */
function folderTree(el,onPick,pickKey){const paths=(S.facets?.folders||[]);const fp=pickKey||'_fpick';
 const root={kids:new Map(),self:0,name:''};
 for(const p of paths){const parts=p.name.split('\\').filter(Boolean);let node=root,acc='';
  for(const part of parts){acc=acc?acc+'\\'+part:part;let nx=node.kids.get(part);if(!nx){nx={kids:new Map(),self:0,name:part,path:acc};node.kids.set(part,nx)}node=nx}
  node.self=p.count}
 // 自底向上聚合祖先计数（父节点的总数 = 自身 + 全部子孙）
 const agg=n=>{let t=n.self;n.kids.forEach(k=>t+=agg(k));n.total=t;return t};
 agg(root);
 const cur=S.filter.folder;
 const escJs=s=>s.replace(/\\/g,'\\\\').replace(/'/g,"\\'");
 const draw=(node,el)=>{[...node.kids.values()].sort((a,b)=>b.total-a.total||a.name.localeCompare(b.name)).forEach(k=>{
   const d=document.createElement('div');d.className='tnode';
   const hasKids=k.kids.size>0;
   d.innerHTML=`<div class="trow ${cur===k.path?'on':''}"><span class="tgl ${hasKids?'':'leaf'}" onclick="this.textContent=this.textContent==='▸'?'▾':'▸';this.parentNode.nextElementSibling.classList.toggle('hide')">${hasKids?'▾':''}</span><span class="nm" onclick="window.${fp}('${escJs(k.path)}')" title="${esc(k.path)}">${esc(k.name)}</span><span class="cnt">${k.total}</span></div><div class="kids ${hasKids?'':'hide'}"></div>`;
   if(hasKids)draw(k,d.querySelector('.kids'));
   el.appendChild(d)})};
 el.innerHTML=`<div class="tnode"><div class="trow ${!cur?'on':''}" onclick="window.${fp}('')"><span class="tgl leaf"></span><span class="nm" title="">全部</span><span class="cnt">${root.total}</span></div></div>`;
 draw(root,el)}
// 文件页：左侧目录树常驻，右侧该目录影片四种视图（列表/海报/横幅/缩略图）
S.fview=localStorage.getItem('vh_fview')||'list';
async function loadFiles(){const r=await api('/api/facets');if(!r.ok)return;S.facets=r;
 $('#ftreebox').innerHTML='<div class="tree" id="ftreeroot2"></div>';
 window._fpick=p=>pickFileFolder(p);
 folderTree($('#ftreeroot2'));
 const top=(S.facets.folders||[])[0];
 if(!S.filter.folder)S.filter.folder=top?.name||'';
 document.querySelectorAll('#fvgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.fview));
 pickFileFolder(S.filter.folder)}
function pickFileFolder(path){S.filter.folder=path;
 // 不重画树，只按 title 全路径同步高亮——保住用户展开的层级
 document.querySelectorAll('#ftreebox .trow').forEach(rw=>rw.classList.toggle('on',(rw.querySelector('.nm')?.getAttribute('title')||'')===path));
 renderFileVideos()}
function setFileView(v){S.fview=v;localStorage.setItem('vh_fview',v);
 document.querySelectorAll('#fvgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
 renderFileVideos()}
async function renderFileVideos(){const path=S.filter.folder||'';
 const r=await api('/api/videos?'+new URLSearchParams({folder:path,limit:200,sort:$('#sort')?.value||'created'}));
 const items=r.items||[];
 $('#ftitle').textContent=path.split('\\').pop()||path||'全部';$('#ftitle').title=path;$('#fcnt').textContent=items.length+' 个';
 const g=$('#fgrid');
 g.className=S.fview==='list'?'svlist':'grid v-'+S.fview;
 g.innerHTML=items.map(S.fview==='list'?listRowHtml:cardHtml).join('')||'<div class="empty" style="padding:30px">此目录暂无视频</div>'}
// 演员 / 系列 / 番号 三页：都从 facets 取数据，点击跳影片页并带上筛选
// 演员页：左侧三列头像标签，右侧该演员影片；四种视图独立记忆（与系列页同款）
S.aview=localStorage.getItem('vh_aview')||'poster';
async function loadActors(){const r=await api('/api/facets');if(!r.ok)return;
 const list=(r.actors||[]).slice(0,600);
 $('#actorbox').innerHTML=list.map(a=>`<div class="stag astag ${S.curActor===a.name?'on':''}" data-n="${esc(a.name)}" onclick="pickActor(this.dataset.n)"><div class="ap"><img src="/api/actor_photo?v=2&name=${encodeURIComponent(a.name)}" loading="lazy" onerror="imgErr(this)" data-initial="${esc(a.name.slice(0,1))}"></div><b title="${esc(a.name)}">${esc(a.name)}</b><em>${a.count} 部</em></div>`).join('')||'<div class="empty">暂无演员数据，先刮削</div>';
 if(!S.curActor&&S.filter.actor)S.curActor=S.filter.actor;
 if(!S.curActor&&list.length)S.curActor=list[0].name;
 if(S.curActor){document.querySelectorAll('#avgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.aview));pickActor(S.curActor)}}
function pickActor(name){S.curActor=name;
 document.querySelectorAll('#actorbox .stag').forEach(el=>el.classList.toggle('on',el.dataset.n===name));
 renderActorVideos()}
function setActorView(v){S.aview=v;localStorage.setItem('vh_aview',v);
 document.querySelectorAll('#avgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
 renderActorVideos()}
async function renderActorVideos(){if(!S.curActor)return;
 const r=await api('/api/videos?'+new URLSearchParams({actor:S.curActor,limit:2000}));
 const items=r.items||[];
 $('#atitle').textContent=S.curActor;$('#acnt').textContent=items.length+' 部';
 const g=$('#agrid');
 g.className=S.aview==='list'?'svlist':'grid v-'+S.aview;
 g.innerHTML=items.map(S.aview==='list'?listRowHtml:cardHtml).join('')||'<div class="empty" style="padding:30px">该演员暂无影片</div>'}
// 系列页：左侧三列系列标签，右侧该系列影片；四种视图（列表/海报/横幅/缩略图）独立记忆
S.sview=localStorage.getItem('vh_sview')||'poster';
async function loadSeries(){const r=await api('/api/facets');if(!r.ok)return;
 S.facets=r;   // 供 renderSeriesVideos 按原名查中文标题
 const list=(r.series||[]).slice(0,600);
 $('#seriesbox').innerHTML=list.map(x=>`<div class="stag ${S.curSeries===x.name?'on':''}" data-n="${esc(x.name)}" onclick="pickSeries(this.dataset.n)"><b title="${esc(x.name)}">${esc(x.name_zh||x.name)}</b><em>${x.count} 部</em></div>`).join('')||'<div class="empty">暂无系列数据</div>';
 // 从别处按系列筛选跳过来时（filterBy('series')）直接选中该系列
 if(!S.curSeries&&S.filter.series)S.curSeries=S.filter.series;
 if(!S.curSeries&&list.length)S.curSeries=list[0].name;
 if(S.curSeries){document.querySelectorAll('#svgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.sview));pickSeries(S.curSeries)}}
function pickSeries(name){S.curSeries=name;
 document.querySelectorAll('#seriesbox .stag').forEach(el=>el.classList.toggle('on',el.dataset.n===name));
 renderSeriesVideos()}
function setSeriesView(v){S.sview=v;localStorage.setItem('vh_sview',v);
 document.querySelectorAll('#svgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
 renderSeriesVideos()}
async function renderSeriesVideos(){if(!S.curSeries)return;
 const r=await api('/api/videos?'+new URLSearchParams({series:S.curSeries,limit:2000}));
 const items=r.items||[];
 const cur=(S.facets?.series||[]).find(x=>x.name===S.curSeries);
 $('#stitle').textContent=(cur&&cur.name_zh)||S.curSeries;$('#scnt').textContent=items.length+' 部';
 const g=$('#sgrid');
 g.className=S.sview==='list'?'svlist':'grid v-'+S.sview;
 g.innerHTML=items.map(S.sview==='list'?listRowHtml:cardHtml).join('')||'<div class="empty" style="padding:30px">该系列暂无影片</div>'}
// 番号页：左侧三列番号标签，右侧该番号影片；四种视图独立记忆（同系列/演员/文件页）
S.cview=localStorage.getItem('vh_cview')||'poster';
async function loadCodes(){const r=await api('/api/facets');if(!r.ok)return;
 const list=(r.codes||[]).slice(0,1500);
 $('#codebox').innerHTML=list.map(x=>`<div class="stag ${S.curCode===x.name?'on':''}" data-n="${esc(x.name)}" onclick="pickCode(this.dataset.n)"><b title="${esc(x.name)}">${esc(x.name)}</b><em>${x.count} 部</em></div>`).join('')||'<div class="empty">暂无番号数据</div>';
 if(!S.curCode&&$('#q').value)S.curCode=$('#q').value;
 if(!S.curCode&&list.length)S.curCode=list[0].name;
 if(S.curCode){document.querySelectorAll('#cvgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===S.cview));pickCode(S.curCode)}}
function pickCode(code){S.curCode=code;
 document.querySelectorAll('#codebox .stag').forEach(el=>el.classList.toggle('on',el.dataset.n===code));
 renderCodeVideos()}
function setCodeView(v){S.cview=v;localStorage.setItem('vh_cview',v);
 document.querySelectorAll('#cvgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
 renderCodeVideos()}
async function renderCodeVideos(){if(!S.curCode)return;
 const r=await api('/api/videos?'+new URLSearchParams({q:S.curCode,limit:2000}));
 const items=(r.items||[]).filter(v=>((v.scrape||{}).code||'').toUpperCase()===S.curCode.toUpperCase()||(v.name||'').toUpperCase().includes(S.curCode.toUpperCase()));
 $('#ctitle').textContent=S.curCode;$('#ccnt').textContent=items.length+' 部';
 const g=$('#cgrid');
 g.className=S.cview==='list'?'svlist':'grid v-'+S.cview;
 let shown=items;
 if(S.merged){const seen=new Set();shown=shown.filter(v=>{const k=codeKey(v)||('__'+v.vid);if(seen.has(k))return false;seen.add(k);return true})}
 g.innerHTML=shown.map(S.cview==='list'?listRowHtml:cardHtml).join('')||'<div class="empty" style="padding:30px">该番号暂无影片</div>';
 if(S.merged)markMerged(g,shown,items)}
// 分页：一次只画一页，否则 2000 张卡会同时发 2000 个缩略图请求，把后端拖死
/* 时间戳显示：日志/任务里存的是完整 ISO（2026-11-21T18:20:34+08:00），
   一屏 200 行时这一串占了每行 1/3 宽度，而真正要看的是「几号几点」。
   今天/昨天的给相对词，其余给 MM-DD HH:mm；完整值放进 title，hover 仍能看全。
   new Date() 解析失败时原样返回，绝不把时间显示成 Invalid Date。 */
function fmtLogTime(ts){if(!ts)return '';
 const d=new Date(ts);if(isNaN(d))return String(ts);
 const p=n=>String(n).padStart(2,'0');
 const hhmm=p(d.getHours())+':'+p(d.getMinutes());
 const now=new Date(),mid=new Date(now.getFullYear(),now.getMonth(),now.getDate());
 const day=new Date(d.getFullYear(),d.getMonth(),d.getDate());
 const diff=Math.round((mid-day)/86400000);
 if(diff===0)return '今天 '+hhmm;
 if(diff===1)return '昨天 '+hhmm;
 return `${p(d.getMonth()+1)}-${p(d.getDate())} ${hhmm}`}
function fmtLogFull(ts){const d=new Date(ts);if(isNaN(d))return String(ts);
 return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')} ${String(d.getHours()).padStart(2,'0')}:${String(d.getMinutes()).padStart(2,'0')}:${String(d.getSeconds()).padStart(2,'0')}`}
/* 页码按钮画几个，按 .filters 的可用行宽算，**不能量 .pager 自己**：
   .pager 是 flex-basis:100% 的 flex 子项，默认 min-width:auto 让它无法收缩到内容以下，
   所以「先量宽度、再塞按钮、宽度被按钮撑大」会自我强化——从 1638 缩到 1024 时
   量到的是上一次布局留下的 745px，于是塞进 14 个按钮，最小宽度 756px 把 .filters 顶出视口，
   整页出现横向滚动（实测 docScrollW=1101 / innerW=1024）。
   .filters 是块级 flex 容器、宽度由 .smain（flex:1;min-width:0）决定，与 pager 内容无关，
   量它再减左右内边距（22px×2）才是稳定的可用宽度。

   两档尺寸（与 CSS 里的 @media 断点一一对应，改一处必须改另一处）：
     w>=700：按钮 34/间距 5（slot 39）+「跳至」输入框 + 首末页键
     w<700 ：按钮 30/间距 4（slot 34），去掉跳页框省出宽度放页码
   各段预留：cnt 74、「跳至」组 86（输入框 52 + 标签 24 + 间距 5，实测值）、
   组间 gap 合计 20。按这套常量算，1024 下能放 5 个页码（与改前持平），
   1638 下能放满 15 个（改前固定 5 个）。 */
function pagerFit(){const f=document.querySelector('#v-lib_films .filters');
 const cs=f?getComputedStyle(f):null;
 let w=f?f.clientWidth-(parseFloat(cs.paddingLeft)||0)-(parseFloat(cs.paddingRight)||0):0;
 // 影片页隐藏时（如从详情页 closeDetail 里调 render()）量到的 clientWidth 是 0，
 // 会退化到 show:3 并把分页器画成窄屏样式，回到列表页却不重画——实测就是这样把 1638 下的
 // 页码从 15 个掉到 3 个。这里按布局常量反推：视口 − 侧栏188 − swrap内边距40 − 筛选栏282 − filters内边距44。
 // 三个实测点都对得上（1638→1084、1280→726、1024→470），showView 里还会再按真实宽度重画一次。
 if(w<=0){const vw=document.documentElement.clientWidth;
  const side=vw>900?188:0;
  const fs=document.querySelector('#v-lib_films .swrap');
  const filmSide=(fs&&!fs.classList.contains('side-hidden')&&vw>900)?282:0;
  w=Math.max(240,vw-side-40-filmSide-44)}
 const wide=w>=700;
 const slot=wide?39:34;
 const cntW=74,jumpW=wide?86:0,grpGap=20;
 const withEnds=w>=480;
 const fixed=4+(withEnds?2:0)+2;   // 4 个翻页键 + 首末页 + 两个省略号位
 const show=Math.floor((w-cntW-jumpW-grpGap-fixed*slot)/slot);
 return {show:Math.max(3,Math.min(15,show)),withJump:wide,withEnds,slot}}
/* 页码序列：窗口居中，靠近两端时向中间收，避免出现「1 … 3 4 5」这种只剩一个的省略号 */
function pageSeq(page,pages,show){
 const half=Math.floor(show/2);
 let a=Math.max(1,page-half),b=Math.min(pages,a+show-1);
 a=Math.max(1,b-show+1);
 const out=[];
 if(a>1){out.push(1);if(a>2)out.push('gap')}
 for(let i=a;i<=b;i++)out.push(i);
 if(b<pages){if(b<pages-1)out.push('gap');out.push(pages)}
 return out}
function pagerJump(input,pages){const n=parseInt(input.value,10);
 if(!n||n<1||n>pages){input.value='';return}
 input.value='';if(n!==S.page)gotoPage(n)}
function pagerJumpKey(e,pages){if(e.key==='Enter'){e.preventDefault();e.target.blur()}
 else if(e.key==='Escape'){e.target.value='';e.target.blur()}}
function renderPager(total,pages){const el=$('#pager');if(!el)return;
 S.pagerTotal=total;S.pagerPages=pages;   // resize 时按新宽度重画用
 if(pages<=1){el.innerHTML=`<span class="cnt">${total} 项</span>`;return}
 const {show,withJump,withEnds}=pagerFit();
 const nums=pageSeq(S.page,pages,show).map(x=>x==='gap'
  ?`<span class="gap">…</span>`
  :`<button class="${x===S.page?'on':''}" onclick="gotoPage(${x})" title="第 ${x} 页"${x===S.page?' aria-current="page"':''}>${x}</button>`).join('');
 const first=`<button onclick="gotoPage(1)" ${S.page===1?'disabled':''} title="首页">«</button>`;
 const prev=`<button onclick="gotoPage(${S.page-1})" ${S.page===1?'disabled':''} title="上一页">‹</button>`;
 const next=`<button onclick="gotoPage(${S.page+1})" ${S.page===pages?'disabled':''} title="下一页">›</button>`;
 const last=`<button onclick="gotoPage(${pages})" ${S.page===pages?'disabled':''} title="末页">»</button>`;
 el.innerHTML=`<span class="cnt">${total} 项</span>
 <div class="pgmid"><div class="pgrp">${withEnds?first:''}${prev}</div><div class="pgrp">${nums}</div><div class="pgrp">${next}${withEnds?last:''}</div></div>
 ${withJump?`<div class="pjump"><span>跳至</span><input id="pgin" type="number" min="1" max="${pages}" placeholder="${pages}"
   onkeydown="pagerJumpKey(event,${pages})" onblur="pagerJump(this,${pages})" title="输入页码后回车跳转" aria-label="跳转到页码"></div>`:''}`}
function gotoPage(n){S.page=n;render();window.scrollTo({top:0,behavior:'smooth'})}
// 视图模式：海报 / 横幅 / 缩略图，记住上次的选择
// 主题：白色 / 暗色，记住选择，加载即应用（按钮在顶栏）
function applyTheme(t){document.documentElement.setAttribute('data-theme',t);localStorage.setItem('vh_theme',t);const b=$('#themeBtn');if(b)b.title=t==='light'?'切换暗色主题':'切换白色主题'}
function toggleTheme(){applyTheme(document.documentElement.getAttribute('data-theme')==='light'?'dark':'light')}
applyTheme(localStorage.getItem('vh_theme')||'dark');
S.view=localStorage.getItem('vh_view')||'poster';
function setView(v){S.view=v;localStorage.setItem('vh_view',v);render();
 document.querySelectorAll('#vgrp button').forEach(b=>b.classList.toggle('on',b.dataset.v===v))}
// 文件大小角标：海报右下角显示，省得点进详情才知道多大
function fmtSize(b){if(!b)return '';return b>=1073741824?(b/1073741824).toFixed(1)+'G':Math.round(b/1048576)+'M'}
// 刮削有时把 "DASD-397-LTX.mp4" 的标题只记成 "DASD"（截断的前缀），
// 这种残名认不出片，展示层退回完整文件名；人工改过的、非前缀的标题不受影响。
function dispTitle(v){const t=(v.scrape?.title||v.title||'').trim();const base=(v.name||'').replace(/\.[^.]+$/,'');
 if(!t)return base||v.name||'';
 if(base&&base.toLowerCase().startsWith(t.toLowerCase())&&base.length>t.length+3)return base;
 return t}
// 通用影片卡片（海报/横幅/缩略图三种 CSS 变体共用同一套标记）
function cardHtml(v){const s=v.scrape||{};const gz=s.genres_zh||s.genres||[];const t=dispTitle(v);const zh=(s.title_zh||'').trim();const disp=zh||t;const initial=disp.slice(0,1).toUpperCase();const src=viewSrc(v);const poster=src?`<img src="${esc(src)}" data-initial="${esc(initial)}" loading="lazy" onerror="imgErr(this)">`:esc(initial);
 // Emby 式标题行：番号 + 片名（中文优先，hover 提示原题）；副行只留 年份 · 时长
 const ttl=(s.code&&!disp.toUpperCase().includes(s.code))?(s.code+' '+disp):disp;
 const bits=[];
 if(s.year)bits.push(esc(s.year));
 if(s.duration_min)bits.push(s.duration_min+' 分钟');
 if(!bits.length)bits.push(v.size?fmtSize(v.size):esc((v.ext||'').toUpperCase()));
 const sub=bits.join('<span class="dot">·</span>');
 // LTX 修复版：原来作为第 4 个角标压在海报左下，和来源/时长/体积挤成一片。
 // 改成副行尾部的金色小字标记——信息还在，海报上只留 3 个角标。
 const ltx=(v.tags||[]).some(t=>t.name==='LTX');
 return `<div class="card ${S.sel===v.vid?'sel':''}">
 <div class="poster" title="点击查看详情" onclick="openDetail('${v.vid}')">${poster}
  <span class="tagl ${v.source_type==='xunlei'?'':'local'}">${v.source_type==='xunlei'?'网盘':'本地'}</span>
  ${s.duration_min?`<span class="tagr">${s.duration_min} 分钟</span>`:''}
  ${v.size?`<span class="tagb">${fmtSize(v.size)}</span>`:''}
  <div class="tovl" title="${esc(t)}">${esc(ttl)}</div>
  <div class="playmask"><button class="bigplay" title="立即播放" onclick="event.stopPropagation();doPlay('${v.vid}',this)" onmouseenter="warmOne('${v.vid}')"><svg class="ico-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5 18.5 12 8 18.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div>
 </div>
 <div class="meta"><h3 title="点击播放：${esc(t)}" onclick="event.stopPropagation();doPlay('${v.vid}')" onmouseenter="warmOne('${v.vid}')">${esc(ttl)}</h3>
 <div class="sub">${sub}${ltx?'<span class="dot">·</span><span class="ltx-mark" title="LTX 修复版">LTX</span>':''}</div>
 ${gz.length?`<div class="tags-mini" title="${esc(gz.join(' / '))}">${gz.slice(0,3).map(g=>`<span>${esc(g)}</span>`).join('')}${gz.length>3?`<span class="more">+${gz.length-3}</span>`:''}</div>`:''}
 <div class="cact">
  <button title="播放" onclick="event.stopPropagation();doPlay('${v.vid}',this)"><svg class="ico-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5 18.5 12 8 18.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
  <button title="复制流地址" onclick="event.stopPropagation();copyStream('${v.vid}')">⧉</button>
  <button title="查看详情" onclick="event.stopPropagation();openDetail('${v.vid}')">⋯</button>
  <button class="sp" title="重新刮削" onclick="event.stopPropagation();doScrapeOne('${v.vid}')">⟳</button>
 </div></div></div>`}
// 列表行（系列页「列表」视图）：横排小图 + 标题点击播放
function listRowHtml(v){const s=v.scrape||{};const gz=s.genres_zh||s.genres||[];const t=dispTitle(v);const zh=(s.title_zh||'').trim();const disp=zh||t;const initial=disp.slice(0,1).toUpperCase();const src=viewSrc(v);
 const ttl=(s.code&&!disp.toUpperCase().includes(s.code))?(s.code+' '+disp):disp;
 return `<div class="vrow"><div class="vt" onclick="openDetail('${v.vid}')">${src?`<img src="${esc(src)}" loading="lazy" onerror="imgErr(this)" data-initial="${esc(initial)}">`:esc(initial)}</div>
 <div class="vi"><h4 title="${esc(t)}（点击播放）" onclick="doPlay('${v.vid}')">${esc(ttl)}</h4>
 <div class="vm">${[s.year,s.duration_min?fmtDur(s.duration_min):'',v.size?fmtSize(v.size):''].filter(Boolean).join(' · ')||esc(v.name)}</div>
 <div class="tags-mini" title="${esc(gz.join(' / '))}">${gz.slice(0,6).map(g=>`<span>${esc(g)}</span>`).join('')}${gz.length>6?`<span class="more">+${gz.length-6}</span>`:''}</div></div>
 <div class="vact"><button title="播放" onclick="doPlay('${v.vid}',this)"><svg class="ico-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5 18.5 12 8 18.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></button><button title="复制流地址" onclick="copyStream('${v.vid}')">⧉</button><button title="查看详情" onclick="openDetail('${v.vid}')">⋯</button></div></div>`}
function render(){const g=$('#grid');$('#empty').hidden=S.items.length>0;
 g.className='grid v-'+(S.view||'poster');
 const pages=Math.max(1,Math.ceil(S.items.length/PAGE_SIZE));
 if(S.page>pages)S.page=pages;if(S.page<1)S.page=1;
 renderPager(S.items.length,pages);
 // 标题旁显示「命中 / 全库」，筛完不用去数分页器
 const allTotal=(S.statsTotal||S.items.length);
 setFilmCount(S.items.length, allTotal);
 const from=(S.page-1)*PAGE_SIZE;
 const row=S.view==='list'?listRowHtml:cardHtml;
 let pageItems=S.items.slice(from,from+PAGE_SIZE);
 if(S.merged){const seen=new Set();pageItems=pageItems.filter(v=>{const k=codeKey(v)||('__'+v.vid);if(seen.has(k))return false;seen.add(k);return true})}
 g.innerHTML=pageItems.map(row).join('');
 if(S.merged)markMerged(g,pageItems)}
// 合并角标：显示同番号实际影片数与"含重复/不同片段"判断。
function markMerged(root,shown,sourceItems){const all=groupByCode(sourceItems||S.items);for(const v of shown){const k=codeKey(v);const list=k?all.get(k)||[]:[];if(list.length<2)continue;
  const el=root.querySelector('[onclick*="openDetail(\''+v.vid+'\')"]')?.closest('.card,.vrow');if(!el)continue;
  const kind=kindOf(list);el.dataset.multi=list.length;
  const badge=document.createElement('span');badge.className='multi-badge '+(kind==='含重复'?'dup':'');
  badge.textContent=list.length+' 部 · '+kind;
  badge.title='该番号下 '+list.length+' 部影片：'+(kind==='含重复'?'存在体积相同的疑似重复文件':'体积各不相同，应为不同片段')+'（点进详情查看并逐部播放）';
  (el.querySelector('.poster')||el.querySelector('.vt')||el).appendChild(badge)}}
// 同番号多影片区块：共享元数据已在详情页顶部展示，这里逐部列出实际影片，
// 每部带播放按钮与"疑似重复/不同片段"判断，方便区分片段还是重复源文件。
async function copySibPath(btn){const inp=btn.parentNode.querySelector('.sib-path-input');if(!inp)return;try{await writeClipboard(inp.value);toast('路径已复制')}catch(e){toast('复制失败',true)}}
function siblingsHtml(list,curVid){if(!list||list.length<2)return '';
 const dup=list.some(x=>x.kind==='疑似重复');
  const rows=list.map(x=>{const cur=x.vid===curVid;const kb=x.kind==='疑似重复'?'dup':'seg';
   const hint=x.tag_hint?' <span class="sib-hint">'+esc(x.tag_hint)+'</span>':'';
   const path=x.play_value||'';
   const pathHtml=path?'<div class="sib-path"><input class="sib-path-input" value="'+esc(path)+'" readonly title="'+esc(path)+'"><button class="sib-path-copy" title="复制路径" onclick="event.stopPropagation();copySibPath(this)">⧉</button></div>':'';
   return '<div class="sib-row'+(cur?' cur':'')+'">' +
    '<div class="sib-main">' +
    '<span class="sib-name" title="'+esc(x.name)+'">'+esc(x.name)+'</span>'+hint+
    '<span class="sib-size">'+fmtSize(x.size||0)+'</span>'+
    '<span class="sib-kind '+kb+'">'+esc(x.kind)+'</span>'+
    '<button class="sib-play" title="播放这部" onclick="event.stopPropagation();doPlay(\''+x.vid+'\',this)">▶ 播放</button>'+
    '<button class="sib-copy" title="复制地址" onclick="event.stopPropagation();copyStream(\''+x.vid+'\')">⧉ 地址</button>'+
    '<button class="sib-del" title="删除这部" onclick="event.stopPropagation();askDeleteVideo(\''+x.vid+'\',this)">✕ 删除</button>'+
    (cur?'<span class="sib-cur">当前</span>':'')+'</div>'+pathHtml+'</div>'}).join('');
 return '<div class="sc-sec">同番号影片 · '+list.length+' 部'+(dup?' <span class="sib-dup-all">含疑似重复</span>':' <span class="sib-seg-all">均为不同片段</span>')+'</div>'+
  '<div class="sib-list">'+rows+'</div>'}
function fmtDur(m){if(!m)return '';const h=Math.floor(m/60),mm=m%60;return h?(h+'小时'+(mm?mm+'分':'')):(mm+'分钟')}
async function openDetail(vid){const r=await api('/api/videos/'+vid);if(!r.ok)return toast(r.error,1);S.sel=vid;
 // 详情入栈成独立历史条目（showView 里是 replaceState），浏览器后退才能回到来源页而不是跳出系统
 if(location.hash!=='#video/'+vid){try{location.hash='video/'+vid}catch(e){}}
 const v=r.item;const host=$('#videohost');host.scrollTop=0;
 const sib=r.siblings||[];
 const s=v.scrape||{};const acts=(s.actors||[]),gens=(s.genres||[]);
  _LB_URLS=(s.extrafanart_urls||[]).slice(0,20);   // 剧照灯箱用，详情视图不依赖 S.items
 const tsrc=thumbSrc(v);const t0=dispTitle(v);const tzh=(s.title_zh||'').trim();
 // 主标题中文优先；副行浅蓝显示日文原题（有翻译且两者不同才显示）
 const ttl=(s.code&&!((tzh||t0).toUpperCase().includes(s.code)))?(s.code+' '+(tzh||t0)):(tzh||t0);
 const f=(label,key,val,type='text')=>`<div class="field"><label>${label}</label><input id="f_${key}" type="${type}" value="${esc(val??'')}"></div>`;
 // 简介字段：javboss 源的 overview 只是「厂商、系列」的拼串，不是真简介，详情区不展示
 const fakeOv=[s.studio,s.series].filter(Boolean).join('、');
 // javboss 拼串特征：以「番号、」开头或内嵌「发售日期、」——不是真简介
 // javboss 拼串都以「番号 …」开头（不管后面分隔符是「·」还是「、」），真简介不会
 const realOv=s.overview&&s.overview!==fakeOv&&!/^番号/.test(s.overview);
 // 番号做金色徽标前置展示；标题里已有的番号前缀去掉，避免同屏出现三遍
 let titleTxt=ttl;
 if(s.code){const cre=new RegExp('^'+s.code.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+'[\\s·._\\-]*','i');titleTxt=(ttl.replace(cre,'').trim()||ttl)}
 const facts=[['发售日期',s.release_date?esc(s.release_date):''],['厂商',s.studio?esc(s.studio):''],['片商',s.publisher?esc(s.publisher):''],['导演',s.director?esc(s.director):''],['系列',s.series_zh||s.series||''],['原始文件',`<span class="fn" title="${esc(v.name)}">${esc(v.name)}</span>`]].filter(x=>x[1]);
 // 预览抽帧：按片长取 4 个分布均匀的时间点（正片 15%~90%），后端按秒缓存
 const dur=(s.duration_min||0)*60;
 const prevs=[];
 if(dur>=180){for(const f of[.15,.4,.65,.9]){const t=Math.max(30,Math.round(dur*f/10)*10);if(t<dur-20&&!prevs.includes(t))prevs.push(t)}}
  // 类别做成可点击 chip，提到首屏；facts 改为横排定义项，减少纵向占用
  const catHtml=gens.length?`<div class="sc-cats">${(()=>{const gz=s.genres_zh||[];
    return gens.map((a,i)=>`<span class="chip2" title="${esc(gz[i]||a)}（点击筛选）" onclick="filterBy('genre','${esc(a)}')">${esc(gz[i]||a)}</span>`).join('')})()}</div>`:'';
  const introHtml=realOv?`<div class="sc-intro"><div class="sc-intro-lb">简介</div>
    <div class="sc-ov collapsed" id="sc_ov">${esc(s.overview_zh||s.overview)}${s.overview_zh?'<span class="sc-ov-src">原文：'+esc(s.overview)+'</span>':''}</div>
    <button class="sc-ov-toggle" onclick="toggleScOv(this)" hidden>展开全文</button></div>`:'';
  host.innerHTML=`<div class="dscene">
  <div class="sc-back" style="background-image:url('${esc(tsrc)}')"></div><div class="sc-shade"></div>
  <button class="close" title="关闭（Esc）" onclick="closeDetail()">×</button>
  <button class="backbtn" onclick="closeDetail()" title="返回来源页">← 返回</button>
  <div class="sc-top">
   <div class="sc-poster">${tsrc?`<img src="${esc(tsrc)}" onerror="this.parentNode.classList.add('broken')">`:''}<div class="sc-empty">${esc(s.code||ttl.slice(0,2))}</div></div>
   <div class="sc-head">
    ${s.code?`<div class="sc-code">${esc(s.code)}</div>`:''}
    <h2>${esc(titleTxt)}</h2>
    ${tzh&&titleTxt!==t0?`<div class="sc-torig">${esc(t0)}</div>`:''}
    <div class="sc-meta">${s.year?`<span class="pill">${esc(s.year)}</span>`:''}${s.duration_min?`<span class="pill">${fmtDur(s.duration_min)}</span>`:''}${v.rating?`<span class="pill rat">★ ${v.rating}</span>`:''}${s.uncensored===true?'<span class="pill uc">无码</span>':''}${v.scrape?.scrape_source?`<span class="pill src">${esc(v.scrape.scrape_source)}</span>`:''}<span class="pill">${v.source_type==='xunlei'?'迅雷网盘':'本地文件'}</span></div>
    <div class="sc-facts">${facts.map(x=>`<span class="fact"><em>${x[0]}</em>${x[1]}</span>`).join('')}</div>
     ${acts.length?`<div class="sc-actors"><span class="ac-lb">演员</span>${acts.map(a=>`<span class="ac-chip" title="查看 ${esc(a)} 的影片" onclick="filterBy('actor','${esc(a)}')"><img src="/api/actor_photo?v=2&name=${encodeURIComponent(a)}" loading="lazy" data-initial="${esc(a.slice(0,1))}" onerror="imgErr(this)">${esc(a)}</span>`).join('')}</div>`:''}
    ${catHtml}
    <div class="sc-btns"><button class="sbtn primary" onclick="doPlay('${v.vid}',this)"><svg class="ico-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5 18.5 12 8 18.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg> 播放</button><button class="sbtn" onclick="copyStream('${v.vid}')">⧉ 复制地址</button><button class="sbtn" onclick="doScrapeOne('${v.vid}')">⟳ 重新刮削</button>${(s.trailer_urls||[]).length?`<a class="sbtn" href="${esc(s.trailer_urls[0])}" target="_blank" rel="noopener">▶ 预告片</a>`:''}<button class="sbtn danger" onclick="askDeleteVideo('${v.vid}',this)">删除影片</button></div>
    ${sib.length<2 && v.play_action?.value?`<div class="sc-fullpath"><span class="fp-label">文件路径（${v.source_type==='xunlei'?'网盘':'本地'}）</span><input class="fp-input" value="${esc(v.play_action.value)}" readonly title="${esc(v.play_action.value)}"><button class="sbtn" onclick="copyPath(this)">⧉ 复制</button></div>`:''}
    <div class="sc-result" id="scrape_result">${v.scrape?.scrape_source?`<span class="spill hit">✓ ${({javboss:'JavBoss',mdcx:'MDCx',MDCx:'MDCx内核',mdcx_net:'MDCx内核',tmdb:'TMDB',amane:'Amane'})[v.scrape.scrape_source]||esc(v.scrape.scrape_source)} 刮削</span>`:''}</div>
    ${introHtml}
   </div>
  </div>
  <div class="sc-body">
   ${siblingsHtml(sib,v.vid)}
   ${prevs.length?`<div class="sc-sec">预览</div><div class="sc-prev">${prevs.map(t=>{const mm=Math.floor(t/60),ss=String(t%60).padStart(2,'0');return `<div class="pframe" onclick="doPlay('${v.vid}')"><img src="/api/thumbnail/${v.vid}?t=${t}" loading="lazy" onload="this.classList.add('ld')" onerror="this.parentNode.classList.add('nope')"><span class="pt">${mm}:${ss}</span></div>`}).join('')}</div>`:''}
   ${(s.extrafanart_urls||[]).length?`<div class="sc-sec">剧照 · ${s.extrafanart_urls.length}</div><div class="sc-gallery">${s.extrafanart_urls.slice(0,20).map((u,i)=>`<a href="javascript:;" onclick="openLightbox(${i})" title="点击查看大图"><img src="${esc(u)}" loading="lazy" onerror="galleryErr(this)"></a>`).join('')}</div>`:''}
   <details class="editbox"><summary>编辑信息</summary>
   <div class="edit-grid">${f('标题','title',v.scrape?.title)}${f('年份','year',v.scrape?.year,'number')}${f('季 / 集','season',v.scrape?.season,'number')}${f('集号','episode',v.scrape?.episode,'number')}</div>
   <div class="field"><label>简介</label><textarea id="f_overview">${esc(v.scrape?.overview)}</textarea></div>
   <div class="field"><label>标签</label><div class="detail-tags">${S.tags.map(t=>{const on=(v.tags||[]).some(x=>x.id===t.id);return `<button class="chip ${on?'on':''}" style="${on?'background:'+esc(t.color):''}" onclick="setTag('${v.vid}',${t.id},${!on})">${esc(t.name)}</button>`}).join('')}</div></div>
   <div class="field"><label>文件路径（${v.source_type==='xunlei'?'网盘':'本地'}）</label><div class="path-copy"><input class="path-input" value="${esc(v.play_action?.value)}" readonly title="${esc(v.play_action?.value)}"><button class="sbtn" onclick="copyPath(this)">⧉ 复制</button></div></div>
   ${v.remote_id&&v.remote_id!==v.play_action?.value?"<div class=\"field\"><label>原始标识</label><input value=\"${esc(v.remote_id)}\" readonly title=\"${esc(v.remote_id)}\"></div>":""}
   <div class="detail-actions"><button class="sbtn primary" onclick="saveDetail('${v.vid}')">保存修改</button>
    <button class="sbtn danger" onclick="askDeleteVideo('${v.vid}',this)">删除影片</button></div>
   <div class="hint">手改过的字段会被锁定，后续同步和刮削都不会覆盖。删除会移除库记录；本地源文件一并删除，网盘源文件移到回收站（可恢复）。</div></details>
   <div class="sc-sec">相似影片</div><div class="sc-similar" id="sc_similar"><span class="sim-hint">正在找同类影片…</span></div>
  </div></div>`;
  setupDetailLayout();
  loadSimilar(v);
  showView('video')}
/* 相似影片：按类别取一批同类，随机挑 6 张。
   列表接口 /api/videos 支持 genre 精确筛选；跳过当前片，不足 6 张就按实际数量显示。
   用 Promise.all 并发取两个类别，避免串行等待。 */
async function loadSimilar(v){
 const box=$('#sc_similar');if(!box)return;
 const genres=(v.scrape?.genres||[]).filter(Boolean);
 if(!genres.length){box.innerHTML='<span class="sim-hint">没有类别信息，无法推荐</span>';return}
 const picks=genres.slice(0,2);
 try{
  const lists=await Promise.all(picks.map(g=>api('/api/videos?genre='+encodeURIComponent(g)+'&limit=24')));
  let items=[];
  lists.forEach(d=>{(d.items||[]).forEach(it=>{if(it.vid!==v.vid&&!items.some(x=>x.vid===it.vid))items.push(it)})});
  // 洗牌后取 6 张
  for(let i=items.length-1;i>0;i--){const j=Math.floor(Math.random()*(i+1));[items[i],items[j]]=[items[j],items[i]]}
  items=items.slice(0,6);
  box.innerHTML=items.length?items.map(it=>cardHtml(it)).join(''):'<span class="sim-hint">暂无同类影片</span>';
 }catch(e){box.innerHTML='<span class="sim-hint">推荐加载失败</span>'}
}
/* 详情页简介：默认收起 3 行，内容确实超出才显示「展开全文」。
   用 scrollHeight>clientHeight 判断而不是字数——中文/日文每行字数差异很大。 */
function setupDetailLayout(){
 const ov=$('#sc_ov'),btn=document.querySelector('.sc-ov-toggle');
 if(!ov||!btn)return;
 ov.classList.toggle('collapsed',true);
 // 图还没加载完时高度可能不准，两帧后再判定
 requestAnimationFrame(()=>requestAnimationFrame(()=>{
  btn.hidden=ov.scrollHeight<=ov.clientHeight+2;
 }))}
function toggleScOv(btn){
 const ov=$('#sc_ov');if(!ov)return;
 const open=ov.classList.toggle('expanded');
 ov.classList.toggle('collapsed',!open);
 btn.textContent=open?'收起':'展开全文'} 
function closeDetail(){S.sel=null;render();showView(S.lastView||'lib_films')}
async function saveDetail(vid){const keys=['title','year','season','episode','overview'];const body={};keys.forEach(k=>{const e=$('#f_'+k);if(e)body[k]=e.value===''?null:(['year','season','episode'].includes(k)?Number(e.value):e.value)});
 const r=await api('/api/videos/'+vid,{method:'PATCH',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});toast(r.ok?'已保存':r.error,!r.ok);if(r.ok){await load();openDetail(vid)}}
async function setTag(vid,id,on){const r=await api(`/api/videos/${vid}/tags`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({tag_id:id,on})});if(r.ok){await load();openDetail(vid)}else toast(r.error,1)}
async function doSync(plugin,b){b.disabled=true;
 // 网盘同步是多段链路（扫描入库 → 重建云盘索引 → 刮本次新增），实测 30 秒起步，
 // 文案要让人知道为什么变慢，而不是以为卡死。
 b.textContent=plugin==='clouddrive2'?'同步中…（索引+刮削）':'同步中…';
 try{const r=await api('/api/sync/'+plugin,{method:'POST'});if(r.ok){toast(`同步完成：新增 ${r.added} / 已在库 ${r.updated} / 软删除 ${r.soft_deleted}`);if(r.hint)toast(r.hint);
  // 链路附加段：索引与刮削结果不报出来，用户会以为「同步完还是没刮」
  if(r.index)toast(r.index.ok?`云盘索引已重建：${r.index.count} 个视频 / ${r.index.dirs} 个目录`:`云盘索引重建失败（${r.index.reason||'见日志'}），沿用旧索引`,!r.index.ok);
  if(r.scrape&&(r.scrape.total||r.scrape.failed)){toast(`刮削新增：成功 ${r.scrape.done} / 失败 ${r.scrape.failed}`+(r.scrape.pending_left?` · 剩 ${r.scrape.pending_left} 条待批量刮削`:''),r.scrape.failed>0)}
  if(r.warnings?.length)toast('警告：'+r.warnings[0],1);if(r.errors?.length)toast('部分错误：'+r.errors[0],1)}else{toast(r.error||'同步失败',1);if(r.hint)toast(r.hint,1)}}
 catch(e){toast('请求失败：'+e,1)}finally{b.disabled=false;b.textContent=SYNC_NAMES[plugin]||'同步';await load()}}
/* 同步入口按插件能力动态渲染：local_scan 恒有；clouddrive2 等装了才显示。
   SYNC_PLUGS 缓存一次，避免每次进页面重复拉 /api/plugins。
   按钮文字只在 SYNC_NAMES 一处定义：doSync 的 finally 复原也读它，
   否则同一个映射要维护两份，删插件时容易漏掉其中一份。 */
let SYNC_PLUGS=null;
const SYNC_NAMES={local_scan:'同步本地',clouddrive2:'同步挂载盘'};
/* --top-h 必须跟着顶栏实际高度走，不能写死 65px。
   顶栏高度随视口和按钮数量变化（1024 折行时 82.6px、900 时 145px），而粘顶元素
   （.film-side 的 top、.sticky-head、详情页的 × / ← 返回）全部从它推导——
   差 17~80px 这些元素就钻进顶栏底下或被顶栏吃掉。
   用 ResizeObserver 而不是只在启动时量一次：同步按钮是异步渲染的（等 /api/plugins），
   顶栏高度要等它们出来才定；窗口缩放也会改。 */
function syncTopH(){
 const t=document.querySelector('.top');if(!t)return;
 const h=+t.getBoundingClientRect().height.toFixed(1);
 if(h>0)document.documentElement.style.setProperty('--top-h',h+'px');
 // 主导航宽度也要跟着走：详情页「← 返回」的 left 从 --side-w 推导。
 // 窄屏下 .side 是抽屉（fixed，不占位），所以那个断点里 --side-w 归零。
 const s=document.querySelector('.side');
 const sw=s&&getComputedStyle(s).position!=='fixed'?+s.getBoundingClientRect().width.toFixed(1):0;
 document.documentElement.style.setProperty('--side-w',sw+'px')}
if(window.ResizeObserver)new ResizeObserver(syncTopH).observe(document.querySelector('.top'));
/* 视口变宽越过 900 断点时把抽屉状态清掉：否则 --side-w 已归零、抽屉的 transform 也失效，
   但 body 上还挂着 nav-open，遮罩会留下一层灰。 */
window.addEventListener('resize',()=>{syncTopH();
 // 分页能画几个页码取决于 .pager 的实际宽度，视口变了要按新宽度重画（否则窄屏还留着 15 个页码）
 if(S.pagerPages>1&&$('#v-lib_films')&&!$('#v-lib_films').hidden)renderPager(S.pagerTotal,S.pagerPages);
 if(window.innerWidth>900&&document.body.classList.contains('nav-open'))toggleNav(false)});
syncTopH();
/* 窄屏主导航抽屉：只在 ≤900 生效（按钮在桌面隐藏）。
   不记忆开合状态——刷新后抽屉自己开着会挡住内容，默认收起才是对的。 */
function toggleNav(force){
 const open=force===undefined?!document.body.classList.contains('nav-open'):!!force;
 document.body.classList.toggle('nav-open',open);
 const b=$('#burger');if(b){b.title=open?'收起导航菜单':'打开导航菜单';b.textContent=open?'✕':'☰'}}
/* 同步源清单只拉一次：顶栏按钮与任务页的数据源行都要用它，
   分两处各拉一遍会多一次 /api/plugins 请求，还会让两边看到的源不一致。 */
async function ensureSyncPlugs(){
 if(SYNC_PLUGS)return SYNC_PLUGS;
 SYNC_PLUGS=[];
 try{const pl=await api('/api/plugins');
  SYNC_PLUGS=(pl.items||[]).filter(p=>(p.capabilities||[]).includes('sync')&&p.name!=='local_scan')}catch(e){}
 return SYNC_PLUGS}
async function renderSyncBars(){const plugs=await ensureSyncPlugs();
 document.querySelectorAll('.syncbar').forEach(el=>{el.innerHTML=
  `<button class="btn" onclick="doSync('local_scan',this)">同步本地</button>`+
  plugs.map(p=>`<button class="btn" onclick="doSync('${p.name}',this)">${esc(SYNC_NAMES[p.name]||('同步 '+p.name))}</button>`).join('')});
 syncTopH()}
/* 刮削链路进度框：挂在触发按钮后面，显示四段各自的实时进度 */
function scProg(b,html){let el=$('#scrape_prog');if(!el){el=document.createElement('div');el.id='scrape_prog';b.parentNode.appendChild(el)}el.innerHTML=html}
/* 跑一轮刮削链路（本地刮削 → 推 Amane → 拉回执 → 补译文）。
   为什么合成一个按钮：这四步原来分散在「批量刮削」「缺项番号推送」「Amane 回执」
   「元数据翻译」四处，各自有开关和间隔，实测结果是「推了没人收」（78 次预览 0 次写库）。
   dry=true 是预览轮：不提交 Amane、不回写 Amane 元数据、不跑翻译。阶段1 本地刮削照常跑
   （只补空字段、不打站），所以预览仍然看得到「这一轮刮到什么」。
   单次请求会跑完四段（翻译阶段可达数分钟），期间按钮保持「运行中…」并显示阶段进度。 */
async function runChain(b,dry){
  if(b&&b.disabled)return;
  const oldTxt=b?b.textContent:'',oldDis=b?b.disabled:false;
  if(b){b.disabled=true;b.textContent=dry?'预览中…':'运行中…'}
  const steps={scrape:'本地刮削',amane_push:'推 Amane',amane_pull:'拉回执',translate:'补译文'};
  scProg(b,`<span class="mini">${dry?'预览轮':'运行中'}：${Object.values(steps).join(' → ')}</span>`);
  try{
    const r=await api('/api/scrape_chain',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({dry_run:!!dry})});
    if(!r.ok){toast(r.error||'链路失败',1);return}
    toast(r.message||'链路完成',!r.ok);
    // 阶段明细：每段一行，失败/跳过单独标色，避免「一句话看不出是哪段卡住」
    const rows=Object.entries(r.stages||{}).map(([k,st])=>{
      const bad=st.ok===false,skip=st.skipped;
      const txt=st.error?(bad?'失败：'+st.error:'跳过：'+st.error)
        :k==='scrape'?`成功 ${st.done||0} / 保留 ${st.kept||0} / 失败 ${st.failed||0}${st.left?`（余 ${st.left}）`:''}`
        :k==='amane_push'?`筛出 ${st.screened||0} / 提交 ${st.submitted||0}`+(st.dry_run?'（预览）':'')
        :k==='amane_pull'?`命中 ${st.matched||0} / 有变化 ${st.changed||0} / 更新 ${st.updated||0}`+(st.apply?'（写库）':'（预览）')
        :`译好 ${st.translated||0} / 共 ${st.total||0}`;
      return `<span class="spill ${bad?'err':(skip?'':'hit')}" title="${esc(st.error||'')}">${bad?'✗':(skip?'–':'✓')} ${steps[k]||k} · ${esc(txt)} · ${st.seconds||0}s</span>`})
      .join('<span class="sarrow">→</span>');
    scProg(b,rows+`<span class="mini">合计 ${r.seconds||0}s</span>`);
  }catch(e){toast('链路请求失败：'+e,1)}
  finally{
    if(b&&b.isConnected){b.disabled=oldDis;b.textContent=oldTxt}
    await loadFacets();await load();if(!$('#v-video').hidden&&S.sel)openDetail(S.sel);
    if(!$('#v-tasks').hidden)loadTasks();
  }}
/* 刮削结果链：每个源一行 pill——✓命中(绿) ✗未命中(灰) ✗异常(橙)，尾部接最终结果 */
function renderScrapeResult(r){const el=$('#scrape_result');if(!el)return;
 if(!r||r.ok===false){el.innerHTML=`<span class="spill err">✗ ${esc(r?.error||'刮削失败')}</span>`;return}
 const L={javboss:'JavBoss',mdcx:'MDCx',mdcx_net:'MDCx内核',amane:'Amane',tmdb:'TMDB'};
 const tried=r.tried||[];
 const siteOf=x=>String(x.site||'').replace(/^https?:\/\//,'');
 const pills=tried.map(t=>{const at=(t.attempts||[]).map(a=>`${siteOf(a)}${a.hit?'✓':'✗'}${a.ms||0}ms`).join(' / ');
  const brief=(t.attempts||[]).map(a=>siteOf(a)+(a.hit?'✓':'✗')).join('/');
  {const cls=t.submitted?'warn':(t.hit?'hit':(t.detail?'err':''));return `<span class="spill ${cls}" title="${esc(at)}">${t.submitted?'↻':(t.hit?'✓':'✗')} ${L[t.source]||t.source}${t.site?' @'+siteOf(t):''}${t.ms!=null?' · '+t.ms+'ms':''}${brief?' ['+esc(brief)+']':''}${t.detail?' · '+esc(t.detail):''}</span>`}}).join('<span class="sarrow">→</span>')+(tried.length?'<span class="sarrow">→</span>':'');
 const tail=r.status==='scraped'?'<span class="spill hit">✓ 已更新</span>'
  :r.status==='kept'?'<span class="spill">= 保留原数据</span>'
  :r.status==='error'?'<span class="spill err">✗ 刮削失败</span>'
  :'<span class="spill">– 未命中，写入占位</span>';
 el.innerHTML=pills+tail+(r.warning?`<span class="mini">${esc(r.warning)}</span>`:'')}
async function doScrapeOne(vid){const btn=document.querySelector(`#v-video .sbtn[onclick*="doScrapeOne('${vid}')"]`)
  ||[...document.querySelectorAll('.cact .sp,.vact button')].find(b=>(b.getAttribute('onclick')||'').includes(`doScrapeOne('${vid}')`));
 const old=btn?btn.innerHTML:'';if(btn){btn.disabled=true;btn.innerHTML='⟳ 刮削中…'}
 const res=$('#scrape_result');if(res)res.innerHTML='<span class="spill">⟳ 正在按配置顺序查询刮削源…</span>';
 try{const r=await api('/api/scrape/'+vid,{method:'POST'});
  const msg=!r.ok?(r.error||'刮削失败')
   :r.status==='kept'?'未命中新数据，已保留现有信息'
   :r.status==='scraped'?'刮削完成（'+((r.tried||[]).find(t=>t.hit)?.source||'')+'）'
   :'未命中：'+(r.warning||'所有源都没有这条');
  toast(msg,!r.ok&&r.ok!==undefined);
  await loadFacets();await load();if(!$('#v-video').hidden)await openDetail(vid);
  renderScrapeResult(r)}
 catch(e){toast('刮削请求失败：'+e,true);renderScrapeResult(null)}
 finally{if(btn){btn.disabled=false;btn.innerHTML=old}}}
// 播放请求锁：取链 + 弹迅雷要 1 秒上下，用户看没反应会连点，连点就会投递出多个任务
const PLAYING=new Set();
async function doPlay(vid,btn){
 if(PLAYING.has(vid))return;            // 连点只认第一次
 PLAYING.add(vid);
 const old=btn?btn.innerHTML:'';   // 图标是 SVG，必须存 innerHTML 而非 textContent
 if(btn){btn.disabled=true;btn.textContent='···'}
 try{const r=await api('/api/play/'+vid,{method:'POST'});
  if(!r.ok){toast(r.error||'播放失败',1);return}
  // 合并成一条提示：原来两条会连刷两屏，看不清哪条是结果
  toast(`已唤起 ${r.action}${r.hint?'｜'+r.hint:''}`);
 }catch(e){toast('请求失败：'+e,1)}
 finally{setTimeout(()=>{PLAYING.delete(vid);if(btn){btn.disabled=false;btn.innerHTML=old||'<svg class="ico-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5 18.5 12 8 18.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>'}},1200)}}
// 悬停预取直链：取链要过无头浏览器，冷态 1.5~3 秒。提前取好，点下去就是秒开
const WARMED=new Set();
let warmTmr=null;
function warmOne(vid){
 if(!vid||WARMED.has(vid))return;
 clearTimeout(warmTmr);
 warmTmr=setTimeout(()=>{if(WARMED.has(vid))return;WARMED.add(vid);
  api('/api/pan_warm/'+vid,{method:'POST'}).catch(()=>{})},120)}
// 迅雷的剪贴板监听会直接弹出「新建任务」，所以复制地址本身就是一种投递方式
// 剪贴板：navigator.clipboard 在 http/非安全上下文或被拒权限时不可用，
// 退回隐藏 textarea + execCommand('copy')（旧式权限模型下仍可用）。
async function writeClipboard(text){
  try{ if(navigator.clipboard&&window.isSecureContext){await navigator.clipboard.writeText(text);return true} }catch(e){}
  try{
    const ta=document.createElement('textarea');ta.value=text;
    ta.style.cssText='position:fixed;left:-9999px;top:0;opacity:0';
    document.body.appendChild(ta);ta.focus();ta.select();
    const ok=document.execCommand('copy');ta.remove();return ok
  }catch(e){return false}
}
async function copyStream(vid){try{const r=await api('/api/stream_url/'+vid);if(!r.ok)return toast(r.error,1);
  const ok=await writeClipboard(r.url);toast(ok?'流地址已复制，粘给迅雷即可边下边播':'复制失败，请手动复制',!ok)}catch(e){toast('复制失败：'+e,1)}}
async function copyPath(btn){const input=btn.parentNode.querySelector('.path-input,.fp-input');if(!input)return;try{const ok=await writeClipboard(input.value);toast(ok?'路径已复制':'复制失败，请手动选择路径',!ok)}catch(e){toast('复制失败：'+e,1)}}
async function renderSettings(){const r=await api('/api/config');const c=r.item;
 // 固定 mpv：网盘+本地统一用它，不再向用户提供播放器选择
 const mpvPath=(c.player?.path||'').trim();
 // 刮削源清单：必须与 plugins/scraper.py 里能识别的 src 名一一对应。
 // amane 之前漏在这里：config.json 里已生效的源在界面上看不到，序号也串位（4/3/2/5）。
 const SRCDEF=[['amane','Amane 库'],['javboss','JavBoss 本地库'],['mdcx','视频同目录 nfo'],['mdcx_net','MDCx 内核联网'],['tmdb','TMDB 兜底']];
 window._so=(c.scrape?.sources||['javboss','mdcx_net']).slice();
 /* 渲染顺序 = 真实生效顺序：已点亮的源按 window._so 的次序排前面（序号 1..n），
    未点亮的按 SRCDEF 排后面（序号「–」）。原来统一按 SRCDEF 遍历、序号却取
    on.indexOf()，两边基准不同，号码会跳（实测 1/4/3/2/5），↑↓ 也不知道在挪谁。 */
 window.paintSo=function(){const b=$('#srcorder');if(!b)return;const on=window._so;
  const nameOf=k=>(SRCDEF.find(x=>x[0]===k)||[k,k])[1];
  const order=on.concat(SRCDEF.map(x=>x[0]).filter(k=>!on.includes(k)));
  b.innerHTML=order.map(k=>{const i=on.indexOf(k),n=esc(nameOf(k)),off=i<0;
   return `<div class="srcrow"><span class="mini" style="width:16px">${off?'–':i+1}</span><button class="chip ${off?'':'on'}" onclick="toggleSo('${k}')">${n}</button>${off?'':`<button class="btn" onclick="moveSo('${k}',-1)" ${i===0?'disabled':''} title="上移">↑</button><button class="btn" onclick="moveSo('${k}',1)" ${i===on.length-1?'disabled':''} title="下移">↓</button>`}</div>`}).join('')};
 window.toggleSo=function(k){const a=window._so,i=a.indexOf(k);if(i>=0)a.splice(i,1);else a.push(k);paintSo();scheduleCfgSave()};
 window.moveSo=function(k,d){const a=window._so,i=a.indexOf(k),j=i+d;if(i<0||j<0||j>=a.length)return;[a[i],a[j]]=[a[j],a[i]];paintSo();scheduleCfgSave()};
 $('#setbox').innerHTML=`<div class="pghead"><h2>设置</h2><span class="pgs">改动即自动保存 · 播放器固定 mpv（${esc(mpvPath||'系统 PATH')}）</span></div>
<nav class="set-tabs" id="set_tabs">
 <a class="on" href="#sec-library">媒体库</a><a href="#sec-scrape">刮削</a><a href="#sec-storage">存储位置</a>
</nav>
<div class="set-grid">
<section class="set-card" id="sec-library"><div class="set-card-hd"><span class="set-ico">▦</span><div><h3>媒体库</h3><p>视频目录、文件夹分组与封面缓存</p></div></div>
 <div class="field"><label>本地视频目录</label><input id="c_dirs" value="${esc((c.local_dirs||[]).join(', '))}" placeholder="D:/迅雷下载, C:/Users/你/Videos"></div>
 <div class="field"><label>CloudDrive2 挂载点</label><input id="c_mounts" value="${esc((c.clouddrive2?.mount_roots||[]).map(r=>typeof r==='string'?r:(r.path||'')).join(', '))}" placeholder="G:/"></div>
 <div class="hint">「同步本地」扫本地目录；「同步挂载盘」扫挂载点收网盘影片，需 CloudDrive2 已挂载、迅雷账号在线。</div>
 <h4 class="subt">文件夹分组</h4><div id="fgroups"></div>
 <div class="btnrow"><button class="btn" onclick="addFgroup()">＋ 添加分组</button><button class="btn primary" onclick="saveFgroups()">保存分组</button></div>
 <div class="hint">分组 = 几个文件夹的集合，影片页顶部「分组」下拉按它过滤。</div>
 <h4 class="subt">封面缩略图</h4>
 <div class="field"><label>全库预热（正片 60 秒处抽帧）</label><div class="btnrow"><button class="btn" onclick="warmThumbs(this)">预热全部封面</button><span id="warm_info" class="mini"></span></div></div>
 <div class="hint">跑完一遍后列表秒开；没预热也能用，新卡片封面会排队现抽。</div>
</section>
<section class="set-card" id="sec-scrape"><div class="set-card-hd"><span class="set-ico">⇄</span><div><h3>刮削</h3><p>数据源顺序、站点凭证与请求参数</p></div></div>
 <h4 class="subt">刮削源顺序</h4>
 <div class="field"><label>点亮才用，↑↓ 调顺序，命中即停</label><div id="srcorder"></div></div>
 <div class="hint" id="src_status">正在读取刮削源状态…</div>
 <h4 class="subt">JavDB / JavBus</h4>
 <div class="field"><label>JavDB 镜像站点（每行一个）</label><textarea id="c_mdcx_sites" rows="3" placeholder="https://javdb582.com&#10;https://javdb580.com">${esc((c.scrape?.mdcx_sites||['https://javdb582.com','https://javdb580.com']).join('\n'))}</textarea></div>
 <div class="field"><label>JavDB Cookie</label><textarea id="c_javdb_cookie" rows="3" placeholder="从浏览器 Network → search 请求复制整段 Cookie">${esc(c.scrape?.javdb_cookie||'')}</textarea></div>
 <div class="field"><label>JavBus Cookie（留空沿用 MDCx）</label><textarea id="c_javbus_cookie" rows="3" placeholder="从 javbus 登录后复制 Cookie">${esc(c.scrape?.javbus_cookie||'')}</textarea></div>
 <label class="chk"><input type="checkbox" id="c_javbus_on" ${c.scrape?.javbus_enable!==false?'checked':''}> 启用 JavBus 站族</label>
 <div class="hint">显示 <code>******</code> 表示已配置，不改动即保留。</div>
 <h4 class="subt">请求参数</h4>
 <div class="field two-col"><span class="mini">间隔（秒）</span><input id="c_mdcdelay" type="number" step="0.1" min="0" max="10" value="${c.scrape?.mdcx_delay??1.5}"><span class="mini">超时（秒）</span><input id="c_mdctimeout" type="number" min="5" max="120" value="${c.scrape?.mdcx_timeout??20}"></div>
 <div class="field"><label>代理（可选，留空直连）</label><input id="c_mdcxproxy" value="${esc(c.scrape?.mdcx_proxy||'')}" placeholder="http://127.0.0.1:7890"></div>
</section>
<section class="set-card wide" id="sec-tools"><div class="set-card-hd"><span class="set-ico">◈</span><div><h3>外部数据源</h3><p>JavBoss 与 MDCx 的本地路径配置</p></div></div>
 <h4 class="subt">JavBoss</h4>
 <div class="field"><label>数据库（留空自动查找）</label><input id="c_jbdb" value="${esc(c.javboss?.db_path||'')}" placeholder="C:/Users/你/AppData/Local/JavBoss/data/javboss.db"></div>
 <div class="field"><label>程序路径（高级流水线用）</label><input id="c_jbexe" value="${esc(c.javboss?.exe_path||'')}" placeholder="自动查找 Downloads"></div>
 <h4 class="subt">MDCx</h4>
 <div class="field"><label>nfo 查找目录（逗号分隔）</label><input id="c_mdcx" value="${esc(c.mdcx?.output_dir||'')}" placeholder="D:/MDCx/成功输出"></div>
 <div class="field"><label>程序路径（高级流水线用）</label><input id="c_mdcxexe" value="${esc(c.mdcx?.exe_path||'')}" placeholder="自动查找"></div>
</section>
<section class="set-card wide" id="sec-storage"><div class="set-card-hd"><span class="set-ico">▤</span><div><h3>数据存储位置</h3><p>运行时数据随迁移搬走；程序与外部源路径仅作查看</p></div></div>
 <div id="storage_paths" class="storage-list"><span class="mini">正在读取存储位置…</span></div>
</section>
</div>
<div class="foot"><span id="cfg_save_state" class="mini">改动即自动保存，无需手动点按钮</span></div>`;
showSrcStatus();loadStoragePaths();renderFgroups();paintSo();bindAutoSave();initSetTabs()}
/* 设置页顶部锚点导航：点击平滑跳转，滚动时高亮当前分区 */
function initSetTabs(){const bar=$('#set_tabs');if(!bar)return;
 bar.addEventListener('click',e=>{const a=e.target.closest('a');if(!a)return;e.preventDefault();
  const id=a.getAttribute('href').slice(1),el=document.getElementById(id);if(!el)return;
  el.scrollIntoView({behavior:'smooth',block:'start'});
  bar.querySelectorAll('a').forEach(x=>x.classList.toggle('on',x===a))
 });
}
async function loadStoragePaths(){const box=$('#storage_paths');if(!box)return;
 try{const r=await api('/api/storage_paths');if(!r.ok)return(box.textContent='读取失败：'+(r.error||''));
  const groups=[['运行时数据','data','迁移时搬走这些'],['程序与功能','program','随程序走，不用搬'],['外部数据源','external','在上方对应区块编辑']];
  box.innerHTML='';
  for(const [title,key,desc] of groups){const sec=document.createElement('div');sec.className='storage-grp';
   const hd=document.createElement('div');hd.className='storage-grp-hd';
   const t=document.createElement('b');t.textContent=title;const d=document.createElement('span');d.textContent=desc;
   hd.append(t,d);sec.appendChild(hd);
   const grid=document.createElement('div');grid.className='storage-grid';
   for(const it of (r[key]||[])){const cell=document.createElement('div');cell.className='storage-item';
    const name=document.createElement('div');name.className='storage-name';name.textContent=it.name;
    const line=document.createElement('div');line.className='storage-line';
    const path=document.createElement('input');path.className='storage-path';path.readOnly=true;path.value=it.path||'（未配置）';path.title=path.value;
    const cp=document.createElement('button');cp.className='storage-copy';cp.textContent='复制';cp.title='复制路径';cp.onclick=()=>copyStoragePath(cp);
    line.append(path,cp);
    const note=document.createElement('div');note.className='storage-note';note.textContent=it.note||'';
    cell.append(name,line,note);grid.appendChild(cell)}
   sec.appendChild(grid);box.appendChild(sec)}
  const a=r.amane||{};const foot=document.createElement('div');foot.className='storage-amane';
  foot.textContent='Amane 元数据：'+(a.reachable?('可访问 · 当前 '+(a.metadata_count??'未知')+' 条'):'当前不可访问')+' · '+a.note;
  box.appendChild(foot)
 }catch(e){box.textContent='读取失败：'+e}}
function copyStoragePath(btn){const inp=btn.parentNode.querySelector('.storage-path');if(!inp)return;
 try{writeClipboard(inp.value).then(ok=>toast(ok?'路径已复制':'复制失败，请手动复制',!ok))}catch(e){toast('复制失败：'+e,1)}}
/* ---- 设置：文件夹分组（自定义命名 + 多目录集合）----
   卡片式编辑：组名 + 每行一个路径的 textarea + 可展开目录树点击追加。
   整体读取 DOM 后一次性 POST，与其它设置区块互不影响。 */
let fgIdx=0;
function fgcardHtml(g,idx){return `<div class="fgrid2"><input class="fgname" value="${esc(g.name||'')}" placeholder="分组名，如：日番 / 修复版"><button class="btn" style="color:#d4537e" onclick="this.closest('.fgcard').remove()">删除</button></div>
<textarea class="fgdirs" rows="3" placeholder="每行一个文件夹路径，如 D:\\迅雷下载\\剧集">${esc((g.folders||[]).join('\n'))}</textarea>
<details><summary>从目录树添加（点击目录名追加到列表）</summary><div class="tree" id="fgtree_${idx}"></div></details>`}
function buildFgroupTree(card){const idx=card.dataset.i;const el=card.querySelector('.tree');if(!el)return;
 window['_fpick_g'+idx]=p=>{if(!p)return;const ta=card.querySelector('.fgdirs');
  const cur=ta.value.split('\n').map(s=>s.trim()).filter(Boolean);
  if(!cur.includes(p))cur.push(p);
  ta.value=cur.join('\n');toast('已添加：'+p)};
 folderTree(el,null,'_fpick_g'+idx)}
async function renderFgroups(){if(!S.facets){const r=await api('/api/facets');if(r.ok)S.facets=r}
 try{const r=await api('/api/folder_groups');if(!r.ok)return;const groups=r.items||[];
  $('#fgroups').innerHTML=groups.map((g,i)=>`<div class="fgcard" data-i="${i}">${fgcardHtml(g,i)}</div>`).join('');
  fgIdx=groups.length;
  document.querySelectorAll('#fgroups .fgcard').forEach(buildFgroupTree)}catch(e){}}
function addFgroup(){const box=$('#fgroups');if(!box)return;const idx=fgIdx++;
 const d=document.createElement('div');d.className='fgcard';d.dataset.i=idx;
 d.innerHTML=fgcardHtml({name:'',folders:[]},idx);box.appendChild(d);buildFgroupTree(d)}
async function saveFgroups(){const groups=[...document.querySelectorAll('#fgroups .fgcard')]
  .map(c=>({name:c.querySelector('.fgname').value.trim(),
            folders:c.querySelector('.fgdirs').value.split('\n').map(s=>s.trim()).filter(Boolean)}))
  .filter(g=>g.name&&g.folders.length);
 const r=await api('/api/folder_groups',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({groups})});
 toast(r.ok?`分组已保存：${groups.length} 个（影片页下拉即刻生效）`:('失败：'+(r.error||'')),!r.ok)}
/* 封面预热：全库抽一次帧，之后列表滚动不再等 */
async function warmThumbs(btn){if(btn)btn.disabled=true;
 try{const r=await api('/api/thumb_warm',{method:'POST'});
  if(!r.ok)return toast(r.error||'启动失败',1);
  toast(`开始预热封面：共 ${r.total} 个，可继续用列表`);
  pollWarm();
 }catch(e){toast('请求失败：'+e,1)}finally{if(btn)btn.disabled=false}}
async function pollWarm(){const el=$('#warm_info');
 try{const r=await api('/api/thumb_warm');
  if(el)el.textContent=r.running?`预热中 ${r.done}/${r.total} · 成功 ${r.hit??0}`:`${r.total?`完成 ${r.hit??0}/${r.total}`:''}`;
  if(r.running)setTimeout(pollWarm,2000);
 }catch(e){}}
/* 刮削源状态：原来「源自检」按钮 + 「JavBoss 生效库」提示是两次 /api/scrape_sources、
   两处展示同一批数据，用户还得点一下才知道库是空的。现在进页面自动读一次，
   一行给出「生效的库 + 条数」，库为空时直接给可执行建议。 */
async function showSrcStatus(){const el=$('#src_status');if(!el)return;
 try{const r=await api('/api/scrape_sources');const j=r.javboss||{};const m=r.mdcx||{};
  const jt=j.ok?('JavBoss <b>'+j.jav+'</b> 条作品 · '+j.covers+' 张封面 · 生效库 <code>'+esc(j.path||'内置')+'</code>'):('JavBoss 不可用：'+esc(j.error||'未找到 javboss.db'));
  const mt=m.ok?('MDCx <b>'+m.nfo+'</b> 个 nfo'):('MDCx 不可用：'+esc(m.error||'未配置输出目录'));
  let warn='';
  if(j.ok&&j.jav===0)warn+='<br><b>JavBoss 库是空的 —— 去它界面里「目录管理」加上视频目录并扫一遍，或点「从 JavBoss 回灌」</b>';
  if(m.ok&&m.nfo===0)warn+='<br><b>MDCx 还没产出 nfo —— 跑一次 MDCx 刮削，或把 nfo 放进内置目录 plugins/scraper/data/mdcx/nfo/</b>';
  el.innerHTML=jt+' · '+mt+warn;
 }catch(e){el.textContent='刮削源状态读取失败：'+e}}

/* 设置页自动保存：控件 change（失焦/确认）即落盘，不再需要点底部按钮。
   刻意用 change 而非 input：文本域每敲一个字符就保存会把 Cookie 写脏，也刷屏状态提示。
   保存成功后不重渲染设置页，避免光标/焦点被打断；只更新底部状态文字。 */
let _cfgSaveTimer=null,_cfgSaving=false,_cfgSaveQueued=false;
function scheduleCfgSave(){clearTimeout(_cfgSaveTimer);
 const st=$('#cfg_save_state');if(st)st.textContent='准备保存…';
 _cfgSaveTimer=setTimeout(doCfgSave,200)}
async function doCfgSave(){if(_cfgSaving){_cfgSaveQueued=true;return}
 _cfgSaving=true;const st=$('#cfg_save_state');if(st)st.textContent='保存中…';
 try{const r=await saveConfig(true);
  if(st)st.textContent=r.ok?('✓ 已自动保存 '+new Date().toLocaleTimeString('zh-CN',{hour12:false})):('保存失败：'+(r.error||''));
 }catch(e){if(st)st.textContent='保存失败：'+e}
 finally{_cfgSaving=false;if(_cfgSaveQueued){_cfgSaveQueued=false;doCfgSave()}}}
function bindAutoSave(){const box=$('#setbox');if(!box)return;
 // 只绑定配置控件（id 以 c_ 开头）；分组卡片有自己的保存逻辑，避免录入中途被空组覆盖
 box.querySelectorAll('[id^="c_"]').forEach(el=>el.addEventListener('change',scheduleCfgSave))}
async function saveConfig(silent){const dirs=($('#c_dirs')?.value||'').split(',').map(s=>s.trim()).filter(Boolean);
 const mounts=($('#c_mounts')?.value||'').split(',').map(s=>s.trim()).filter(Boolean).map(p=>({path:p,source_type:'xunlei'}));
 /* 只提交界面上真正可编辑的字段。player / xunlei 两段原来每次保存都把 args_template、
    network_args_template、play_mode='pan_link'、cd2_open_with='player' 这些写死的常量重写一遍，
    而 db.get_config 的 _force_play_config 读盘时就已收敛成同样的值——重复写入不带信息，
    还让「保存」看起来改动了播放配置。 */
 const body={local_dirs:dirs,clouddrive2:{mount_roots:mounts},
  javboss:{db_path:($('#c_jbdb')?.value||'').trim(),exe_path:($('#c_jbexe')?.value||'').trim()},
  mdcx:{output_dir:($('#c_mdcx')?.value||'').trim(),exe_path:($('#c_mdcxexe')?.value||'').trim()},
  scrape:{sources:(window._so||[]).slice(),
   mdcx_sites:($('#c_mdcx_sites')?.value||'').split('\n').map(s=>s.trim()).filter(Boolean),
   javdb_cookie:($('#c_javdb_cookie')?.value||'').trim(),
   javbus_cookie:($('#c_javbus_cookie')?.value||'').trim(),
   javbus_enable:$('#c_javbus_on')?.checked!==false,
   mdcx_delay:parseFloat($('#c_mdcdelay')?.value||'1.5')||0,
   mdcx_timeout:parseInt($('#c_mdctimeout')?.value||'20')||20,
   mdcx_proxy:($('#c_mdcxproxy')?.value||'').trim()}};
 const r=await api('/api/config',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
 if(silent)return r;
 toast(r.ok?'配置已保存':r.error,!r.ok);if(r.ok)renderSettings()}
/* 日志页：原来 200 行平铺，一屏只能看 20 行、还得逐行读时间戳才找得到一条 ERROR。
   现在四件事：
   1) 级别/插件/条数三个筛选——SQL 是 ORDER BY id DESC LIMIT n，只能取最近的 N 条，
      所以筛选必须在前端做（后端不支持按级别过滤），先取回再筛。
   2) 时间独立成列并缩写（今天/昨天 + 时分），完整时间进 title。
   3) 正文折两行，点开看全部；detail 单独一行灰字。
   4) 筛完的条数与总条数一起显示，避免「筛完以为日志丢了」。 */
let LOGS=[];
async function renderLogs(keepFilter){
 const r=await api('/api/logs?limit=2000').catch(()=>({items:[]}));
 LOGS=r.items||[];
 // 插件下拉按实际出现过的插件生成，不写死——插件删了/加了这里自动跟着变
 const plugins=[...new Set(LOGS.map(x=>x.plugin))].filter(Boolean).sort();
 const f=S.logF||(S.logF={lv:'',plugin:'',n:200});
 if(!keepFilter)S.logF=f;
 const opts=['<option value="">全部插件</option>'].concat(plugins.map(p=>`<option value="${esc(p)}" ${f.plugin===p?'selected':''}>${esc(p)}</option>`)).join('');
 const LV=[['','全部'],['INFO','INFO'],['WARN','WARN'],['ERROR','ERROR']];
 $('#logbox').innerHTML=`
 <div class="pghead"><h2>运行日志</h2><span class="pgs">最近 ${LOGS.length} 条 · 按时间倒序</span>
  <div class="pgact"><button class="btn" onclick="renderLogs(1)" title="重新读取日志">↻ 刷新</button></div></div>
 <div class="logbar">
  <span class="lb">级别</span>
  <div class="lvgrp" id="loglv">${LV.map(([v,n])=>`<button data-v="${v}" class="${f.lv===v?'on':''}" onclick="setLogLv('${v}')">${n}</button>`).join('')}</div>
  <span class="lb">插件</span>
  <select id="logplug" onchange="setLogPlug(this.value)">${opts}</select>
  <span class="lb">显示</span>
  <select id="logcnt" onchange="setLogCnt(this.value)">
   ${[100,200,500,2000].map(n=>`<option value="${n}" ${+f.n===n?'selected':''}>最近 ${n} 条</option>`).join('')}
  </select>
  <span class="lb lsp" id="logsum"></span>
 </div>
 <div id="logrows"></div>`;
 paintLogs()}
function paintLogs(){
 const f=S.logF||{lv:'',plugin:'',n:200};
 const hit=LOGS.filter(x=>(!f.lv||x.level===f.lv)&&(!f.plugin||x.plugin===f.plugin));
 const show=hit.slice(0,+f.n||200);
 const cnt={INFO:0,WARN:0,ERROR:0};
 hit.forEach(x=>{if(cnt[x.level]!==undefined)cnt[x.level]++});
 const sum=$('#logsum');
 if(sum)sum.innerHTML=`命中 <b>${hit.length}</b> 条 · 显示 ${show.length} 条
   <span style="margin-left:6px">INFO ${cnt.INFO} / WARN ${cnt.WARN} / ERROR ${cnt.ERROR}</span>`;
 const box=$('#logrows');if(!box)return;
 box.innerHTML=show.length?`<div class="loglist">${show.map(x=>{
   const cls=x.level==='ERROR'?'err':x.level==='WARN'?'warn':'';
   const msg=esc(x.message||''),det=x.detail?`<span class="dt">${esc(x.detail)}</span>`:'';
   const long=(msg.length+(x.detail||'').length)>110;
   return `<div class="logrow ${cls}"><span class="lv">${esc(x.level)}</span><span class="pg" title="${esc(x.plugin)}">${esc(x.plugin)}</span>
    <span class="ts" title="${esc(fmtLogFull(x.ts))}">${esc(fmtLogTime(x.ts))}</span>
    <span class="msg ${long?'clip':''}" ${long?`onclick="this.classList.toggle('clip')" title="点击展开/收起"`:''}>${msg}${det}${long?'<span class="more">展开</span>':''}</span></div>`}).join('')}</div>`
  :`<div class="empty" style="padding:60px 20px">${LOGS.length?'当前筛选没有命中日志，换个级别或插件试试':'暂无日志'}</div>`}
function setLogLv(v){S.logF.lv=v;document.querySelectorAll('#loglv button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));paintLogs()}
function setLogPlug(v){S.logF.plugin=v;paintLogs()}
function setLogCnt(v){S.logF.n=+v;paintLogs()}
function closeModal(){$('#modal').innerHTML='';document.removeEventListener('keydown',_lbKey)}
/* 删除影片：二次确认。先 POST confirm=false 预览能删什么，
   展示给用户确认后才会 confirm=true 真删。网盘条目会移到回收站（可恢复）。 */
async function askDeleteVideo(vid,btn){
 // 预览要走云端核对（取链浏览器可能冷启动），先给按钮即时反馈，避免看起来像没反应
 const b=btn||event?.currentTarget;
 const oldTxt=b?b.textContent:'';
 if(b){b.disabled=true;b.textContent='检查中…'}
 let r;
 try{r=await api('/api/videos/'+encodeURIComponent(vid)+'/delete',{method:'POST',
  headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm:false})})}
 catch(e){if(b){b.disabled=false;b.textContent=oldTxt}return toast('预览失败：'+e,1)}
 if(b){b.disabled=false;b.textContent=oldTxt}
 if(!r.ok)return toast(r.error||'无法删除',1);
 $('#modal').innerHTML=`<div class="modal">
  <h2>删除影片</h2>
  <p style="font-size:13px;line-height:1.8">${esc(r.code||r.name)}<br>
   <span style="color:var(--muted)">${esc(r.path||'无路径')}</span></p>
  <p style="font-size:12px;line-height:1.7;color:var(--muted)">待删目标：${esc(r.name||'未知')}${r.file_id?' · file_id='+esc(r.file_id):''}</p>
  <p style="font-size:12.5px;color:var(--warn);line-height:1.7">
   ${esc(r.reason||'将同时删除库记录与源文件，此操作不可撤销。')}<br>
   ${r.can_delete_file?(r.source_type==='xunlei'?'网盘源文件：<b>移到回收站（可恢复）</b>':'本地源文件：<b>会被删除（不可恢复）</b>'):'源文件：<b>不会删除</b>'}</p>
  <div style="display:flex;gap:10px;margin-top:18px;justify-content:flex-end">
   <button class="btn" onclick="closeModal()">取消</button>
   <button class="btn danger" id="dlg_del_confirm">确认删除</button></div></div>`;
 $('#dlg_del_confirm').onclick=async()=>{
  const b=event.currentTarget;b.disabled=true;b.textContent='删除中…';
  try{const d=await api('/api/videos/'+encodeURIComponent(vid)+'/delete',{method:'POST',
    headers:{'Content-Type':'application/json'},body:JSON.stringify({confirm:true})});
   if(!d.ok){toast(d.error||'删除失败',1);return}
   closeModal();toast('已删除：库记录已移除'+(d.deleted_file?(d.source_type==='xunlei'?'，网盘源文件已移到回收站':'，本地源文件已删除'):(d.error?'，'+d.error:'，源文件未删除')));
   await load();closeDetail();
  }catch(e){toast('删除失败：'+e,1)}finally{if(b.isConnected){b.disabled=false;b.textContent='确认删除'}}
 };
}
/* 剧照 lightbox：页内看大图，支持上一张/下一张、键盘 ← → Esc。
   原来点剧照是 target=_blank 跳新页，离开当前影片；这里改成遮罩内查看，
   图片仍走原链接（DMM 图床偶发失败），失败时显示占位而不是空白。 */
let _LB={urls:[],i:0};
// 详情页的剧照直接挂在按钮的 data 上：详情视图里 S.items 可能为空
// （从轮播直接跳详情时没走列表），只靠 S.sel 去 S.items 找会找不到。
let _LB_URLS=[];
function _lbPaint(){const box=$('#lbimg');if(!box||!_LB.urls.length)return;
 const u=_LB.urls[_LB.i];
 box.innerHTML=`<img src="${esc(u)}" onerror="this.style.display='none';this.nextElementSibling.hidden=false">`+
  `<span class="lb-fail" hidden>图片加载失败（外链）</span>`+
  `<div class="lb-count">${_LB.i+1} / ${_LB.urls.length}</div>`}
function _lbGo(step){if(!_LB.urls.length)return;
 _LB.i=(_LB.i+step+_LB.urls.length)%_LB.urls.length;_lbPaint()}
function _lbKey(e){if(e.key==='Escape')closeModal();else if(e.key==='ArrowLeft')_lbGo(-1);else if(e.key==='ArrowRight')_lbGo(1)}
function openLightbox(i){
 // 优先用详情页渲染时存下的剧照列表；列表视图里则回退到 S.items 查找
 const urls=(_LB_URLS.length?_LB_URLS:((S.items.find(x=>x.vid===S.sel)?.scrape?.extrafanart_urls)||[])).slice(0,20);
 if(!urls.length)return;
 _LB={urls,i:i||0};
 $('#modal').innerHTML=`<div class="lightbox" onclick="if(event.target===this)closeModal()">
  <button class="lb-close" onclick="closeModal()" title="关闭（Esc）">×</button>
  <button class="lb-nav prev" onclick="_lbGo(-1)" title="上一张（←）">‹</button>
  <div class="lb-img" id="lbimg"></div>
  <button class="lb-nav next" onclick="_lbGo(1)" title="下一张（→）">›</button>
 </div>`;
 _lbPaint();document.addEventListener('keydown',_lbKey)}
/* ================== 首页：轮播 + 高分推荐 ==================
   数据来自 /api/home/carousel（只挑已刮削、优先有横幅图的）。seed 由前端生成并
   留在 HERO.seed：切视图回来、刷新页面都复用它，只有点「换一批」才换——否则每次
   进首页都换一批片，用户回头找不到刚才看到的那部。
   横幅图 median 863KB，10 张全量加载就是 8MB+，所以 <img> 不带 src，
   由 heroLoad() 只给「当前张 ±1」挂上地址，翻到哪张再取哪张。 */
const HERO={items:[],i:0,seed:'',timer:null,paused:false,loading:false,
  hover:false,pt:{x:-1,y:-1}};
const HERO_INTERVAL=7000;   // 自动轮播间隔（需求 6~8 秒）

function heroSeed(){return Math.random().toString(36).slice(2,10)}
async function loadHome(reshuffle){
 // 非「换一批」且已有数据时只重画位置，不重建 DOM。heroRender 会把 HERO.i 归零、
 // 并把整段 innerHTML 重写（<img> 的 src 一起丢掉）：实测翻到第 4 张去开详情，
 // 回来跳回第 1 张并重新解码一遍 863KB 横幅图，正是「轮播位置记不住」的来源。
 if(!reshuffle&&HERO.items.length){heroPaint();heroResume();return}
 if(HERO.loading)return;
 HERO.loading=true;
 const sf=$('#herosf');if(sf)sf.disabled=true;
 if(reshuffle||!HERO.seed)HERO.seed=heroSeed();
 // 两张表并行取：轮播 + 高分推荐互不依赖，串行会让首页多等一个往返
 const [c,r]=await Promise.all([
  api('/api/home/carousel?limit=10&seed='+encodeURIComponent(HERO.seed)).catch(()=>({})),
  api('/api/videos?status=scraped&sort=rating&limit=12').catch(()=>({}))]);
 heroRender(c.ok?c.items:[]);
 hrecRender(r.ok?r.items:[]);
 HERO.loading=false;if(sf)sf.disabled=false}

function heroRender(items){
 HERO.items=items||[];HERO.i=0;
 const tr=$('#herotrack'),dots=$('#herodots'),empty=$('#heroempty');
 if(!tr||!dots||!empty)return;
 const n=HERO.items.length;
 empty.hidden=n>0;dots.hidden=n<2;
 $('#heroPrev').hidden=n<2;$('#heroNext').hidden=n<2;
 if(!n){
  tr.innerHTML='';dots.innerHTML='';heroStop();
  // 区分「接口挂了」和「库里真没货」：这里只可能是后者（前者 catch 后同样是 0 条，
  // 但文案给的是排查方向，比一句「暂无数据」有用）
  empty.innerHTML='<b>还没有可轮播的影片</b><span>轮播只取已刮削的条目，先去「任务」里刮一批</span>';
  return}
 tr.innerHTML=HERO.items.map((it,k)=>heroSlideHtml(it,k)).join('');
 dots.innerHTML=HERO.items.map((it,k)=>
  `<button class="${k===0?'on':''}" title="第 ${k+1} 张：${esc(it.title)}" aria-label="第 ${k+1} 张" onclick="heroTo(${k})"></button>`).join('');
 heroPaint();
 heroResume()}

function heroSlideHtml(it,k){
 const code=it.code||'';
 const disp=it.title||it.code||'';
 // 标题里已经带了番号就不重复前缀，避免同屏出现两遍（详情页同一套判定）
 const ttl=(code&&!disp.toUpperCase().includes(String(code).toUpperCase()))?(code+' '+disp):disp;
 const meta=[];
 if(it.year)meta.push(`<span>${esc(it.year)}</span>`);
 if(it.duration_min)meta.push(`<span>${esc(fmtDur(it.duration_min))}</span>`);
 if(it.rating)meta.push(`<span class="rat">★ ${esc(it.rating)}</span>`);
 if((it.actors||[]).length)meta.push(`<span>${esc(it.actors.join(' / '))}</span>`);
 if((it.genres||[]).length)meta.push(`<span>${esc(it.genres.join(' / '))}</span>`);
 const ini=String(disp||'?').trim().slice(0,1).toUpperCase()||'?';
 return `<div class="carousel-slide" data-i="${k}" onclick="heroOpen(${k})" title="${esc(disp)}">
  <div class="carousel-ph"><b>${esc(ini)}</b><em>封面加载失败</em></div>
  <img alt="" data-src="${esc(it.banner||it.poster||'')}" onload="heroImgOk(this)" onerror="heroImgErr(this)">
  <div class="carousel-shade"></div>
  <div class="carousel-body">
   ${code?`<div class="carousel-code">${esc(code)}</div>`:''}
   <h2>${esc(ttl)}</h2>
   ${meta.length?`<div class="carousel-meta">${meta.join('')}</div>`:''}
   ${it.overview?`<p class="carousel-ov">${esc(it.overview_zh||it.overview)}</p>`:''}
   <div class="carousel-btns">
    <button class="primary" onclick="event.stopPropagation();doPlay('${esc(it.vid)}',this)"><svg class="ico-play" viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5 18.5 12 8 18.5z" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg> 播放</button>
    <button onclick="event.stopPropagation();openDetail('${esc(it.vid)}')">详情</button>
    <button onclick="event.stopPropagation();copyStream('${esc(it.vid)}')">⧉ 复制地址</button>
   </div>
  </div></div>`}

function heroPaint(){
 const tr=$('#herotrack');if(!tr)return;
 tr.style.transform=`translateX(${-HERO.i*100}%)`;
 document.querySelectorAll('#herodots button').forEach((b,k)=>b.classList.toggle('on',k===HERO.i));
 const n=HERO.items.length;if(!n)return;
 // 当前张的左右邻居预挂地址：向左翻是瞬时的，不预载就会先看到占位再跳图
 [HERO.i,(HERO.i+1)%n,(HERO.i-1+n)%n].forEach(heroLoad)}
function heroLoad(k){
 const img=document.querySelector(`.carousel-slide[data-i="${k}"] img`);if(!img)return;
 const src=img.dataset.src;
 if(src&&!img.getAttribute('src'))img.src=src}
function heroImgOk(el){const s=el.closest('.carousel-slide');if(s)s.classList.remove('nofoto')}
/* 破图处理：不藏图、不留破图图标，改成整块换成「首字母 + 封面加载失败」的占位，
   版面高度不变（.carousel 是定高的），切到这张时用户能看出是图挂了。 */
function heroImgErr(el){const s=el.closest('.carousel-slide');if(s)s.classList.add('nofoto')}

function heroGo(step){
 const n=HERO.items.length;if(n<2)return;
 HERO.i=(HERO.i+step+n)%n;heroPaint();heroResume()}
function heroTo(k){
 if(k===HERO.i)return;HERO.i=k;heroPaint();heroResume()}
function heroOpen(k){
 // 刚拖过的不算点击：拖拽结束时浏览器仍会补一个 click，会把「滑到下一张」变成「打开详情」
 if(SWIPE.moved)return;
 const it=HERO.items[k];if(it)openDetail(it.vid)}

/* 滑动翻页：触摸 + 鼠标拖拽共用一套判定。
   实测（2026-11-23，390/1024/1280/1440/1600/1920 六档）：
   - 窄屏 ≤720px 箭头被 CSS 隐藏，只剩 9px 圆点可点，手指横滑毫无反应；
   - 桌面端把鼠标按住在图上横向拖动同样没有反应。
   阈值 40px，且横向位移要明显大于纵向（1.2 倍）——竖向滚页时不能误翻。 */
const SWIPE={x:0,y:0,on:false,moved:false};
function swipeBegin(x,y){SWIPE.x=x;SWIPE.y=y;SWIPE.on=true;SWIPE.moved=false}
function swipeFinish(x,y){
 if(!SWIPE.on)return;
 SWIPE.on=false;
 const dx=x-SWIPE.x,dy=y-SWIPE.y;
 if(Math.abs(dx)<40||Math.abs(dx)<Math.abs(dy)*1.2)return;
 SWIPE.moved=true;
 heroGo(dx<0?1:-1);
 // 标志只挡住紧随其后的那一次 click（拖拽后必然补发），随后复位
 setTimeout(()=>{SWIPE.moved=false},0)}
function heroSwipeStart(e){
 const t=e.touches&&e.touches[0];if(t)swipeBegin(t.clientX,t.clientY)}
function heroSwipeEnd(e){
 const t=(e.changedTouches&&e.changedTouches[0]);if(t)swipeFinish(t.clientX,t.clientY)}
// 桌面拖拽：在 .carousel 上按下并移动超过阈值即视为翻页，用 document 收尾防止移出元素丢事件
function heroDragStart(e){
 if(e.button!==0)return;
 swipeBegin(e.clientX,e.clientY)}
function heroDragMove(e){
 if(!SWIPE.on||SWIPE.moved)return;
 const dx=e.clientX-SWIPE.x,dy=e.clientY-SWIPE.y;
 // 拖动中途就判定，用户不必「拖完再等结果」；到阈值立即翻页并置 moved
 if(Math.abs(dx)<40||Math.abs(dx)<Math.abs(dy)*1.2)return;
 SWIPE.moved=true;
 heroGo(dx<0?1:-1)}
function heroDragEnd(e){
 if(!SWIPE.on)return;
 SWIPE.on=false;
 const dx=e.clientX-SWIPE.x,dy=e.clientY-SWIPE.y;
 if(!SWIPE.moved&&Math.abs(dx)>=40&&Math.abs(dx)>=Math.abs(dy)*1.2){
   SWIPE.moved=true;heroGo(dx<0?1:-1)}
 if(SWIPE.moved)setTimeout(()=>{SWIPE.moved=false},0)}
// 拖动常会移出 .carousel 边界，move/up 必须挂在 document 上收尾，否则手势中途丢事件
document.addEventListener('mousemove',e=>{if(SWIPE.on)heroDragMove(e)});
document.addEventListener('mouseup',e=>{if(SWIPE.on)heroDragEnd(e)});

function heroStop(){if(HERO.timer){clearInterval(HERO.timer);HERO.timer=null}}
/* 自动轮播只在「首页可见 + 没被悬停 + 标签页在前台」时跑。三处进来都要走这里：
   进首页、鼠标移出、标签页切回来。 */
function heroResume(){
 heroStop();
 const v=$('#v-home');
 if(!v||v.hidden||HERO.paused||document.hidden||HERO.items.length<2)return;
 HERO.timer=setInterval(()=>heroGo(1),HERO_INTERVAL)}
/* 悬停进入详情页后，mouseleave 不会再触发（指针其实已离开轮播区域，只是视图切走了），
   HERO.paused 就永久停在 true：实测「悬停 → 开详情 → Esc 回首页」后自动轮播不再前进，
   必须把鼠标移出再移入才恢复。这里按指针的真实位置校正一次，
   不依赖浏览器是否补发 mouseleave。 */
function heroSyncPause(){
 const el=$('#hero');if(!el)return;
 const r=el.getBoundingClientRect();
 const over=HERO.hover && r.width>0 &&
   HERO.pt.x>=r.left&&HERO.pt.x<=r.right&&HERO.pt.y>=r.top&&HERO.pt.y<=r.bottom;
 HERO.paused=over;
 over?heroStop():heroResume()}
document.addEventListener('mousemove',e=>{HERO.pt.x=e.clientX;HERO.pt.y=e.clientY},{passive:true});
async function heroShuffle(b){
 b.disabled=true;const old=b.textContent;b.textContent='抽取中…';
 try{await loadHome(true);toast('已换一批（下一批随机）')}
 finally{b.disabled=false;b.textContent=old}}
document.addEventListener('visibilitychange',()=>{document.hidden?heroStop():heroResume()});
// 悬停暂停：mouseenter/mouseleave 只记状态，暂停判定统一交给 heroSyncPause
// （mouseenter 不冒泡，所以用 mouseover 并判断 relatedTarget 是否仍在轮播内）。
document.addEventListener('mouseover',e=>{
 const h=$('#hero');if(!h)return;
 HERO.hover=h.contains(e.target);
 if(!HERO.hover&&h.contains(e.relatedTarget))return;   // 区域内部移动，不算离开
 heroSyncPause()});
document.addEventListener('mouseout',e=>{
 const h=$('#hero');if(!h||!h.contains(e.target))return;
 if(e.relatedTarget&&h.contains(e.relatedTarget))return;
 HERO.pt.x=e.clientX;HERO.pt.y=e.clientY;
 HERO.hover=false;heroSyncPause()});
// 首页的 ←/→ 翻轮播。不并进上面那个全局 keydown：它在非影片/详情视图直接 return，
// 而这里只在首页可见时接管，两者互不重叠。
document.addEventListener('keydown',e=>{
 if(!$('#v-home')||$('#v-home').hidden)return;
 const tag=(e.target.tagName||'').toLowerCase();
 if(tag==='input'||tag==='textarea'||tag==='select')return;
 if(e.key==='ArrowLeft'){e.preventDefault();heroGo(-1)}
 else if(e.key==='ArrowRight'){e.preventDefault();heroGo(1)}});

function hrecRender(items){
 const g=$('#hrecgrid'),c=$('#hreccnt');if(!g)return;
 const list=(items||[]).slice(0,12);
 if(c)c.textContent=list.length?`按评分排序 · 前 ${list.length} 部`:'';
 // 复用影片页的 cardHtml：卡片结构/交互（播放、复制、详情、重新刮削）与影片页完全一致，
 // 不另写一套，否则两处改样式要同步维护两份。
 g.innerHTML=list.length?list.map(cardHtml).join('')
  :'<div class="empty" style="grid-column:1/-1;padding:40px 0 0">还没有已刮削的影片，先去「任务」里刮一批</div>'}
// ---- 视图切换：首页 / 媒体库（影片/演员/文件/系列/番号）/ 网盘 / 任务 / 设置 / 日志 ----
let panTmr=null;
function toggleLibGrp(){const s=$('#libsub');s.classList.toggle('hide');$('#navlib').classList.toggle('closed')}
function showView(v){
 if(v!=='video')S.lastView=v;   // 详情页是独立场景，关闭时回到来源视图
 document.body.classList.toggle('scene-dark',v==='video');   // 详情页整页暗色
 // 窄屏抽屉里点完导航就收起，否则遮罩会挡住刚切过去的页面
 if(document.body.classList.contains('nav-open'))toggleNav(false);
 document.querySelectorAll('.view').forEach(s=>{s.hidden=(s.id!=='v-'+v)});
 document.querySelectorAll('.nav').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
 $('#navlib').classList.toggle('on',v.startsWith('lib_')||v==='video');
 clearTimeout(panTmr);
 // 轮播定时器只该在首页跑：切到别的视图必须停掉，否则后台每 7 秒一次 transform +
 // 每次预载一张 800KB 横幅图，纯属白烧带宽
 if(v!=='home')heroStop();
 // 回首页用 heroSyncPause：指针若还压在轮播上（开着详情时指针没动过）就该保持暂停，
 // 无条件 heroResume 会让「暂停」在切视图后失效
 if(v==='home'){loadHome();heroSyncPause()}
 else if(v==='settings')renderSettings();
 else if(v==='logs')renderLogs();
 else if(v==='pan')loadPan();
 else if(v==='tasks')loadTasks();
 else if(v==='lib_films'){loadFacets();   // 回影片页时刷新 facet 下拉（分组/演员等可能刚在设置里改过）
  // 视图从 hidden 变可见后宽度才成立：进详情页期间 render() 是在隐藏状态下跑的，
  // 分页器可能停在按推算宽度画的版本。这里按真实宽度重画一次（rAF 等布局落定）。
  if(S.pagerPages>1)requestAnimationFrame(()=>renderPager(S.pagerTotal,S.pagerPages))}
 else if(v==='lib_actors')loadActors();
 else if(v==='lib_files')loadFiles();
 else if(v==='lib_series')loadSeries();
 else if(v==='lib_codes')loadCodes();
 try{history.replaceState(null,'','#'+(v==='video'?'video/'+(S.sel||''):v))}catch(e){}
}
async function loadPan(){
  // 播放已固定 mpv 直链，不再拉预载任务；只保留云盘索引面板
  let idx={};
  try{idx=await api('/api/pan_index')}catch(e){}
  $('#panbox').innerHTML=`
  <div class="pghead"><h2>网盘</h2><span class="pgs">云盘文件通过本地代理播放，视频本体仍在网盘，不占本地盘</span>
   <div class="pgact"><button class="btn" onclick="rebuildIdx(this)" title="云盘增删文件后重建路径映射">重建索引</button>
    <button class="btn" onclick="loadPan()" title="重新读取索引状态">↻ 刷新</button></div></div>
  <div class="statrow">
   <div class="stat"><em>已索引视频</em><b>${idx.built?(idx.count||0):'—'}<span class="u">条</span></b></div>
   <div class="stat"><em>云盘目录</em><b>${idx.built?(idx.dirs||0):'—'}<span class="u">个</span></b></div>
   <div class="stat"><em>索引状态</em><b>${idx.built?'已就绪':'未建立'}</b></div>
  </div>
  <div class="act"><h3>云盘索引</h3><p>把挂载盘路径映射成云盘 file_id，取链靠它。云盘增删文件后点右上角「重建索引」刷新一次。</p></div>`;
}
async function rebuildIdx(b){b.disabled=true;const o=b.textContent;b.textContent='重建中…';
 try{const r=await api('/api/pan_index',{method:'POST'});toast(r.ok?`索引完成：${r.count} 个视频`:'失败',!r.ok)}catch(e){toast('请求失败',1)}finally{b.disabled=false;b.textContent=o;loadPan()}}
async function loadTasks(){
 // 三份数据并行取：stats 是计数，schedule 是定时任务配置与上次结果，plugins 决定有哪些同步源。
 // 任何一个失败都不该让整页空白——各自 catch 后按「无数据」渲染。
 const [s,sch] = await Promise.all([
   api('/api/stats').catch(()=>({})),
   api('/api/schedule').catch(()=>({}))]);
 const item=sch.item||{};
 const jobs=item.jobs||[];
 S.schedJobs=jobs;   // renderSyncBars 要按 plugin 对齐「上次运行」，不能再拉一次 /api/schedule
 // 上次结果 → 一行可读文字。last_ok 是 null 表示从没跑过，false 才显示失败。
 const lastTxt=pl=>{const j=jobs.find(x=>x.plugin===pl);
   if(!j||!j.last_run)return '<span>尚未运行过</span>';
   const t=fmtLogTime(j.last_run);
   const cls=j.last_ok===false?'bad':(j.last_ok?'ok':'');
   return `<span class="${cls}">${j.last_ok===false?'失败':'成功'} · ${t}</span>`};
 // 链路结果同时来自「手动跑一轮」与「定时跑」，只落在 logs 表，后端直接从 logs 带过来。
 // 解析的是 core/scrape_chain.summary 的文案：失败数取自「刮削 成功 X / 失败 Y」，
 // 文案里没有失败数（队列已空 / 全跳过）时判为正常，不误报红。
 const scrapeLastTxt=sl=>{
  if(!sl||!sl.ts)return '<span>尚未运行过</span>';
  const m=/失败 (\d+)/.exec(sl.detail||'');
  const bad=m&&+m[1]>0;
  return `<span class="${bad?'bad':'ok'}" title="${esc(sl.detail||'')}">${bad?`失败 ${m[1]}`:'已运行'} · ${fmtLogTime(sl.ts)}</span>`};
 const pend=s.pending||0,total=s.total||0,by=s.by_source||{};
 // 已刮削读后端真实 scraped：无番号条目永远留在 parsed 且不会被刮，
 // 用「总数 - 可刮待处理」会把它们算成已刮削（实测 1483 vs 真实 973）。
 const scraped=s.scraped||0,nocode=s.no_code||0;
 const pct=total?Math.round(scraped/total*100):0;
 const plugs=await ensureSyncPlugs();
 const SRC_HINT={local_scan:'扫 local_dirs 里的本地视频目录',
   clouddrive2:'扫 CloudDrive2 挂载目录，连带重建云盘索引并刮本次新增'};
 // 数据源一行 = 一个源的全部控制：立即同步 + 自动间隔 + 启停开关。
 // 原来「同步片库」与「定时任务」各渲染一遍同一个源，状态文字几乎逐字重复，
 // 同一个动作有两个入口，用户要判断「这里点还是那里点」。
 const srcRow=p=>{const j=jobs.find(x=>x.plugin===p.name);
  const nm=esc(SYNC_NAMES[p.name]||p.name);
  // 后端 schedule.jobs 里没有这个源时（新装插件、DEFAULT_JOBS 还没收录），
  // 开关与间隔无处可写：置灰并说明，比点了没反应诚实。
  const noJob=!j;const s=j||{};
  return `<div class="trow"><div class="tn"><b>${nm}</b><small>${esc(SRC_HINT[p.name]||p.name)}</small></div>
   <div class="ts">${lastTxt(p.name)}${s.running?'<br><span class="warn">运行中…</span>':''}${noJob?'<br><span>未注册定时任务</span>':''}</div>
   <div class="tctl"><input type="number" min="1" max="10080" value="${s.interval_min||60}" ${noJob?'disabled':''} title="自动同步间隔（分钟）" aria-label="${nm}间隔分钟" onchange="setJobInterval('${esc(p.name)}',this.value)"><span class="u">分钟</span>
    <button class="btn runjob" onclick="doSync('${esc(p.name)}',this)" title="立即同步一次">▶ 立即同步</button>
    <button class="sw ${s.enabled?'on':''}" ${noJob?'disabled':''} onclick="toggleJob('${esc(p.name)}')" title="${noJob?'该源未注册定时任务':(s.enabled?'停用':'启用')+'定时自动同步'}" aria-label="启用${nm}定时同步"></button></div></div>`};
 // 维护类任务（翻译 / 缺项推送 / Amane 回执）不是数据源，单独一组，参数子行原样保留
 const mtRow=j=>`<div class="trow"><div class="tn"><b>${esc(j.name)}</b><small>${esc(j.plugin)} · 已运行 ${j.runs||0} 次${jobOptHint(j)}</small></div>
   <div class="ts">${lastTxt(j.plugin)}${j.running?'<br><span class="warn">运行中…</span>':''}</div>
   <div class="tctl"><input type="number" min="1" max="10080" value="${j.interval_min||60}" id="iv_${esc(j.plugin)}" title="间隔（分钟）" aria-label="${esc(j.name)}间隔分钟" onchange="setJobInterval('${esc(j.plugin)}',this.value)"><span class="u">分钟</span>
    <button class="btn runjob" onclick="runJobNow('${esc(j.plugin)}',this)" title="立刻执行一次${esc(j.name)}（不受定时开关影响）" aria-label="立即执行${esc(j.name)}">▶ 执行</button>
    <button class="sw ${j.enabled?'on':''}" onclick="toggleJob('${esc(j.plugin)}')" title="${j.enabled?'停用':'启用'}${esc(j.name)}" aria-label="启用${esc(j.name)}"></button></div></div>
   ${jobOptRow(j)}`;
 const srcNames=['local_scan',...plugs.map(p=>p.name)];
 const maint=jobs.filter(j=>!srcNames.includes(j.plugin));
 $('#taskbox').innerHTML=`
 <div class="pghead"><h2>任务</h2><span class="pgs">同步与刮削都在这里手动触发；开启定时后由后台按间隔自动跑</span>
  <div class="pgact"><button class="btn" onclick="loadTasks()" title="重新读取任务状态">↻ 刷新状态</button></div></div>
 <div class="statrow">
  <div class="stat"><em>影片总数</em><b>${total}<span class="u">条</span></b></div>
  <div class="stat"><em>已刮削</em><b>${scraped}<span class="u">条 · ${pct}%</span></b></div>
  <div class="stat"><em>未刮削</em><b>${total-scraped}<span class="u">条</span></b><i class="s">待刮 ${pend} · 无番号 ${nocode}</i></div>
  <div class="stat"><em>本地 / 网盘</em><b>${by.local||0}<span class="u">/ ${by.xunlei||0}</span></b></div>
 </div>

 <div class="act"><h3>数据源</h3>
  <p>扫描本地目录与挂载的网盘目录，把新文件收进库；每个源一行，手动同步与定时自动同步共用这一行。网盘源同步完会连带重建云盘索引、并刮本次新增。没看到某个源 = 对应插件未加载，去设置里配好挂载点后刷新页面。</p>
  ${srcNames.map(n=>srcRow({name:n})).join('')}
 </div>

 <div class="act"><h3>刮削链路</h3>
  <p>一条链路四段：<b>本地刮削</b>（JavBoss 库 + 同目录 nfo + MDCx 本地缓存，零联网打站）→ <b>推 Amane</b>（把已刮削但缺简介/剧照的番号送去重刮）→ <b>拉回执</b>（把 Amane 刮好的元数据回填，尊重手改字段）→ <b>补译文</b>（标题落库、简介与类别写缓存）。已刮削条目只补空字段；四段的开关与上限在下方「定时任务」的链路那一行配。</p>
  <div class="trow"><div class="tn"><b>刮削链路（一轮）</b><small>待刮 ${pend} 条 · 已刮削 ${scraped} 条 · 全库 ${total} 条 · 缺简介或剧照 ${s.incomplete||0} 条</small></div>
   <div class="ts">${scrapeLastTxt(s.scrape_last)}</div>
   <div class="tctl"><button class="btn" onclick="runChain(this,true)" title="预览这一轮会发生什么：不提交 Amane、不回写 Amane 元数据、不跑翻译（本地刮削照常补空字段）">预览一轮</button>
    <button class="btn primary" onclick="runChain(this,false)" title="真跑一轮完整链路；是否提交 Amane / 写库取决于那一行里的阶段开关">跑一轮</button></div></div>
 </div>

 <div class="act"><h3>定时任务</h3>
  <p>依赖服务进程存活：<code>python app.py</code> 退出后不跑，下次启动从启动时刻重新计时，也不补跑错过的。数据源的自动同步在上方各自那一行里开关；这里管总开关与其余维护类任务。</p>
  <div class="trow"><div class="tn"><b>定时任务总开关</b><small>${item.thread_alive?'调度线程存活':'调度线程未启动（需重启服务）'} · 当前${item.enabled?'已开启':'已关闭'}</small></div>
   <div class="ts">${item.running?'<span class="warn">有任务正在运行</span>':''}</div>
   <div class="tctl"><button class="sw ${item.enabled?'on':''}" id="sw_sched" onclick="toggleSched()" title="${item.enabled?'关闭':'开启'}定时任务" aria-label="定时任务总开关"></button></div></div>
  ${maint.map(mtRow).join('')||'<div class="trow"><div class="tn"><small>还没有可调度的维护任务（后端未注册）</small></div></div>'}
 </div>`;
 syncTopH()}
/* 维护类任务的可选参数：默认全关/限量，避免误点就把番号推出去。
   - scrape_chain.*：四段各自的开关与上限（见 core/scrape_chain.job_options）
   - translate_meta / amane_incomplete / amane_pull：合并前的三条，仍可被单独触发，
     参数行保留在这里只是因为它们还能从 CLI/接口直接跑，任务页已不再渲染。 */
const CHAIN_CT=[["","按番号推断"],["censored","有码"],["uncensored","无码"],["fc2","FC2"],
  ["chinese","国产"],["western","欧美"],["amateur","素人"],["hentai","动画"]];
function jobOptHint(j){
 if(j.plugin==='scrape_chain')return ` · 刮 ${j.scrape_limit??20} 条 · 推 ${j.dry_run!==false?'提交':'预览'} ${j.search_limit??70} 个 · 回执自动写库 ${j.apply_limit??50} 条 · 译文 ${j.translate!==false?'开':'关'} ${j.translate_limit??200} 条`;
 if(j.plugin==='translate_meta')return ` · 每轮 ≤${j.limit||0} 条`;
 if(j.plugin==='amane_incomplete')return ` · ${j.dry_run?'预览模式（不提交）':'真提交'} · ${j.missing==='art'?'缺剧照':j.missing==='overview'?'缺简介':'缺简介或剧照'} · ${j.content_type||'按番号推断'} · ≤${j.limit||0} 个`;
 if(j.plugin==='amane_pull')return ` · ${j.apply?'写库':'仅预览'} · ≤${j.limit||0} 条`;
 return ''}
/* 链路的阶段参数行：四段各一行，开关与上限都在这里改，一次写回整份 jobs。
   刻意不拆成四个独立任务：它们共用同一个间隔，拆开就只能各配各的节奏，
   而实测问题恰恰是「推送 24h 一轮、回执 2h 一轮且只预览」，节奏对不上。 */
const chainSw=(pl,key,on,label,title)=>`<button class="sw wl ${on?'on':''}" onclick="setJobOpt('${esc(pl)}','${key}',!(this.classList.contains('on')))" title="${esc(title)}"><span class="lbl">${on?label[0]:label[1]}</span></button>`;
function jobOptRow(j){
 if(j.plugin==='scrape_chain'){
  const pl=j.plugin;
  return `<div class="trow sub"><div class="tn"><small>① 本地刮削：每轮刮几条待刮（只查本地库/缓存，不打站）。</small></div>
   <div class="tctl"><input type="number" min="0" max="200" value="${j.scrape_limit??20}" aria-label="每轮刮削条数" onchange="setJobOpt('${esc(pl)}','scrape_limit',this.value)"><span class="u">条</span></div></div>
   <div class="trow sub"><div class="tn"><small>② 推 Amane：把已刮削但缺简介/剧照的番号送去重刮。<b>每轮真提交</b>，Amane 刮完后由回执自动写库。</small></div>
    <div class="tctl"><input type="number" min="0" max="500" value="${j.search_limit??70}" aria-label="每轮推送上限" onchange="setJobOpt('${esc(pl)}','search_limit',this.value)"><span class="u">个</span>
     ${chainSw(pl,'dry_run',j.dry_run===false,['提交','预览'],'提交=真送去 Amane 刮削（默认）；预览=只列出将推送的番号')}</div></div>
   <div class="trow sub"><div class="tn"><small>③ 拉回执：把 Amane 已刮好的元数据回填影片显示。<b>每轮自动写库</b>（尊重手改锁定字段、不降 status），无需开关。</small></div>
    <div class="tctl"><input type="number" min="0" max="1000" value="${j.apply_limit??50}" aria-label="每轮回执上限" onchange="setJobOpt('${esc(pl)}','apply_limit',this.value)"><span class="u">条</span></div></div>
   <div class="trow sub"><div class="tn"><small>④ 补译文：标题译好落库，简介与类别写磁盘缓存（按 md5 去重，不重复翻）。</small></div>
    <div class="tctl"><input type="number" min="0" max="10000" value="${j.translate_limit??200}" aria-label="每轮翻译上限" onchange="setJobOpt('${esc(pl)}','translate_limit',this.value)"><span class="u">条</span>
     ${chainSw(pl,'translate',j.translate!==false,['开','关'],'关掉=链路只刮不翻')}</div></div>
   <div class="trow sub"><div class="tn"><small>内容类型（content_type）：留空让 Amane 按番号自动推断；FC2 或国产可显式指定。</small></div>
    <div class="tctl"><select aria-label="内容类型" onchange="setJobOpt('${esc(pl)}','content_type',this.value)">
     ${CHAIN_CT.map(([k,n])=>`<option value="${k}" ${(j.content_type||'')===k?'selected':''}>${n}</option>`).join('')}
    </select></div></div>`;
 }
 if(j.plugin==='translate_meta')return `<div class="trow sub"><div class="tn"><small>每轮翻译上限：0=不限，建议 50~200（50 条约 2 分钟）。缓存按 md5 去重，重复跑不重复翻译。</small></div>
   <div class="tctl"><input type="number" min="0" max="10000" value="${j.limit??50}" id="lim_${esc(j.plugin)}" aria-label="每轮翻译上限" onchange="setJobOpt('${esc(j.plugin)}','limit',this.value)"><span class="u">条</span></div></div>`;
 if(j.plugin==='amane_incomplete'){
  const cts=[['','按番号推断'],['censored','有码'],['uncensored','无码'],['fc2','FC2'],
             ['chinese','国产'],['western','欧美'],['amateur','素人'],['hentai','动画']];
  return `<div class="trow sub"><div class="tn"><small>筛「已刮削但缺简介/剧照」的番号推 Amane。dry_run 开启只预览不提交；关闭后每轮真提交，外部有副作用。</small></div>
   <div class="tctl"><select aria-label="缺失类型" onchange="setJobOpt('${esc(j.plugin)}','missing',this.value)">
     <option value="both" ${j.missing==='both'?'selected':''}>缺简介或剧照</option>
     <option value="overview" ${j.missing==='overview'?'selected':''}>仅缺简介</option>
     <option value="art" ${j.missing==='art'?'selected':''}>仅缺剧照</option></select>
    <input type="number" min="0" max="500" value="${j.limit??10}" aria-label="每轮推送上限" onchange="setJobOpt('${esc(j.plugin)}','limit',this.value)"><span class="u">个</span>
    <button class="sw wl ${j.dry_run?'on':''}" onclick="setJobOpt('${esc(j.plugin)}','dry_run',!(this.classList.contains('on')))" title="${j.dry_run?'当前预览模式（不提交），点开=真提交':'当前真提交，点关=回到预览'}"><span class="lbl">${j.dry_run?'预览':'提交'}</span></button></div></div>
   <div class="trow sub"><div class="tn"><small>内容类型（content_type）：留空让 Amane 按番号自动推断；FC2 或国产可显式指定。</small></div>
    <div class="tctl"><select aria-label="内容类型" onchange="setJobOpt('${esc(j.plugin)}','content_type',this.value)">
     ${cts.map(([k,n])=>`<option value="${k}" ${(j.content_type||'')===k?'selected':''}>${n}</option>`).join('')}
    </select></div></div>`;
 }
 if(j.plugin==='amane_pull')return `<div class="trow sub"><div class="tn"><small>把 Amane 已刮好的元数据回填到影片显示。Amane 刮削是异步的，建议与推送错开间隔；默认只预览，确认无误再开写库。</small></div>
   <div class="tctl"><input type="number" min="0" max="1000" value="${j.limit??50}" aria-label="每轮回执上限" onchange="setJobOpt('${esc(j.plugin)}','limit',this.value)"><span class="u">条</span>
    <button class="sw wl ${j.apply?'on':''}" onclick="setJobOpt('${esc(j.plugin)}','apply',!(this.classList.contains('on')))" title="${j.apply?'当前写库，点关=回到预览':'当前仅预览，点开=写库'}"><span class="lbl">${j.apply?'写库':'预览'}</span></button></div></div>`;
 return ''}
/* 定时任务的三处写入共用 POST /api/schedule。
   关键：后端 merge_config 对 jobs 是**数组整体替换**（子项合并只发生在 schedule 这一层），
   所以这里必须把**完整的 jobs 数组**发上去，只改目标那一项。
   只传 [{plugin:'local_scan'}] 会把 clouddrive2 从配置里删掉——实测踩过一次。
   interval_min 后端会夹到合理区间（非正数回退 60），所以写完必须重拉，界面跟后端实际值走。 */
function schedJobsFor(patchPlugin,patch){
 // 以当前界面持有的 jobs 为基线，保留各类任务参数，避免提交时被 _norm_job 重置
 // 所有任务专属参数都必须原样带上：后端 _norm_job 对缺省字段补默认值，
 // 漏传一个就等于把用户设过的值重置回默认（原来漏了 content_type 与 amane_pull 的
 // apply/limit，改一次间隔就会把「写库」打回「仅预览」、把内容类型打回自动推断）。
 return (S.schedJobs||[]).map(j=>{
  const base={name:j.name,plugin:j.plugin,interval_min:j.interval_min,enabled:j.enabled};
  if(j.plugin==='scrape_chain'){
   // 八个阶段参数原样带回：后端 _norm_job 对缺省字段补默认值，漏一个就等于
   // 把用户调过的上限/开关重置回默认（这条踩过两次，见上面注释）。
   base.scrape_limit=j.scrape_limit??20;base.search_limit=j.search_limit??70;
   base.dry_run=j.dry_run===false;base.content_type=j.content_type||'';
   base.apply_limit=j.apply_limit??50;
   base.translate=j.translate!==false;base.translate_limit=j.translate_limit??200}
  if(j.plugin==='translate_meta')base.limit=j.limit??50;
  if(j.plugin==='amane_incomplete'){base.dry_run=j.dry_run!==false;base.limit=j.limit??10;
   base.missing=j.missing||'both';base.content_type=j.content_type||''}
  if(j.plugin==='amane_pull'){base.apply=j.apply===true;base.limit=j.limit??50}
  return j.plugin===patchPlugin?{...base,...patch}:base})}
async function patchSched(body){
 try{const r=await api('/api/schedule',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
  if(!r.ok)toast(r.error||'保存失败',1);else toast('定时配置已生效');
 }catch(e){toast('保存失败：'+e,1)}
 loadTasks()}
function toggleSched(){const on=$('#sw_sched')?.classList.contains('on');patchSched({enabled:!on})}
function toggleJob(pl){const sw=event.currentTarget;const on=sw.classList.contains('on');
 patchSched({jobs:schedJobsFor(pl,{enabled:!on})})}
function setJobInterval(pl,v){const n=parseInt(v,10);
 if(!n||n<1)return loadTasks();       // 留空/0：不提交，重拉回真实值
 patchSched({jobs:schedJobsFor(pl,{interval_min:n})})}
/* 阶段参数写入：整数字段解析后校验，布尔字段原样传（chainSw 传的是 !on）。
   键名只有 limit 与 scrape_chain 的四个 *_limit 是数字，其余都是布尔——用白名单判定，
   避免把 'false' 这类字符串当数字塞进 limit（后端会夹成 0=不限，反而放大负载）。 */
const JOB_INT_KEYS=['limit','scrape_limit','search_limit','apply_limit','translate_limit'];
function setJobOpt(pl,key,v){
 let val=v;
 if(JOB_INT_KEYS.includes(key)){val=parseInt(v,10);if(isNaN(val)||val<0)return loadTasks()}
 else if(typeof v!=='boolean')val=!!v;
 patchSched({jobs:schedJobsFor(pl,{[key]:val})})}
/* 手动执行一次定时任务：后端 /api/schedule/run/{plugin} 走的是同一条 run_job 链路，
   不受定时总开关影响，但仍受「上一轮没跑完不叠加」保护。
   按钮先禁用防连点；长任务（翻译）同步等待期间按钮保持「执行中…」，跑完 toast 结果并刷新。 */
async function runJobNow(pl,btn){
 if(btn&&btn.disabled)return;
 const old=btn?btn.textContent:'';
 if(btn){btn.disabled=true;btn.textContent='执行中…'}
 try{
  const r=await api('/api/schedule/run/'+encodeURIComponent(pl),{method:'POST'});
  if(r.ok){toast(r.message||'执行完成');if(r.skipped)toast('上一轮仍在运行，本次跳过',1)}
  else{toast(r.error||'执行失败',1);if(r.jobs)toast('可用任务：'+r.jobs.join(', '),1)}
 }catch(e){toast('请求失败：'+e,1)}
 finally{
  if(btn&&btn.isConnected){btn.disabled=false;btn.textContent=old}
  loadTasks()   // 刷新 last_run / 运行结果 / 运行中状态
 }}
// 键盘操作（Emby / Jellyfin 客户端的习惯）：/ 搜索、Esc 关闭、Enter 播放、←→ 翻条目
document.addEventListener('keydown',e=>{
 const tag=(e.target.tagName||'').toLowerCase();
 if(tag==='input'||tag==='textarea'||tag==='select'){if(e.key==='Escape')e.target.blur();return}
 if(e.key==='/'){e.preventDefault();showView('lib_films');$('#q').focus();return}
 if(e.key==='Escape'){if(!$('#v-video').hidden)closeDetail();
  else if(document.body.classList.contains('nav-open'))toggleNav(false);
  else closeModal();return}
 if($('#v-lib_films').hidden&&$('#v-video').hidden)return;   // 翻条目：影片列表或详情页
 if(!S.items.length)return;
 if(e.key==='Enter'&&S.sel){doPlay(S.sel);return}
 if(e.key==='ArrowRight'||e.key==='ArrowLeft'){
  e.preventDefault();let i=S.items.findIndex(v=>v.vid===S.sel);
  i=e.key==='ArrowRight'?(i<0?0:Math.min(S.items.length-1,i+1)):Math.max(0,i-1);
  openDetail(S.items[i].vid);const el=document.querySelector('.card.sel');if(el)el.scrollIntoView({block:'nearest'});}
});
// 视图白名单：启动与 hashchange 两处共用一份，避免加视图时只改了一处。
const VIEWS=['home','lib_films','lib_actors','lib_files','lib_series','lib_codes','pan','tasks','settings','logs'];
 (async()=>{await loadTags();await load();await loadFacets();setView(S.view);renderSyncBars();
 const h=(location.hash||'').replace('#','');
 if(h.startsWith('video/')&&h.length>6){openDetail(h.slice(6));return}
 // 落地页：hash 指定了具体视图就跟它走（书签/刷新保持原地），否则进首页
 showView(VIEWS.includes(h)?h:'home')})();
// 浏览器前进/后退：hash 变了就跟着切（详情页 ↔ 各视图）
window.addEventListener('hashchange',()=>{const h=(location.hash||'').replace('#','');
 if(h.startsWith('video/')&&h.length>6){if(S.sel!==h.slice(6))openDetail(h.slice(6));return}
 if(S.sel!==null)closeDetail();
 if(VIEWS.includes(h))showView(h)});
