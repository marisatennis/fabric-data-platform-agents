

// ---- in-page cross-reference jump ----
function goRef(id){
  var t=document.getElementById(id);
  if(!t) return false;
  clearSearch(true);
  t.scrollIntoView({behavior:'smooth',block:'center'});
  t.classList.add('flash');
  setTimeout(function(){t.classList.remove('flash')},1600);
  return false;
}

// ---- hide-retired toggle ----
var hr=document.getElementById('hideRetired');
if(hr) hr.addEventListener('change',function(e){
  document.querySelectorAll('#storyTable tr.retired').forEach(function(r){r.style.display=e.target.checked?'none':''});
});

// ---- build a section model (h3 + its sibling nodes + its catalogue items) ----
var heads=[].slice.call(document.querySelectorAll('.catbody h3[id]'));
var sections=heads.map(function(h){
  var nodes=[], items=[], n=h.nextElementSibling;
  while(n && n.tagName!=='H3'){
    nodes.push(n);
    if(n.id && n.id.indexOf('item-')===0) items.push(n);
    if(n.querySelectorAll) [].slice.call(n.querySelectorAll('[id^="item-"]')).forEach(function(it){items.push(it);});
    n=n.nextElementSibling;
  }
  return {h:h, nodes:nodes, items:items, hasItems:items.length>0};
});
function secOf(id){var r=null;sections.forEach(function(s){if(s.h.id===id)r=s;});return r;}
function cnt(id){var s=secOf(id);return s?s.items.length:0;}

// ---- nav counts (auto) ----
var links=[].slice.call(document.querySelectorAll('nav.side a'));
var secMap={}; links.forEach(function(a){secMap[a.dataset.sec]=a;});
sections.forEach(function(s){
  var a=secMap[s.h.id]; if(!a || !s.items.length) return;
  var b=document.createElement('span'); b.className='nc'; b.textContent=s.items.length; a.appendChild(b);
});

// ---- KPI dashboard (auto-computed from the catalogue DOM) ----
function statusOf(it){
  var p=[].slice.call(it.querySelectorAll('.pill'));
  for(var i=0;i<p.length;i++){
    var t=(p[i].textContent||'').trim().toLowerCase();
    if(t==='approved'||t==='confirmed'||t==='draft'||t==='proposed') return t;
  }
  return null;
}
var total=0; sections.forEach(function(s){total+=s.items.length;});
var usItems=secOf('cat-us').items;
var retired=usItems.filter(function(r){return r.classList&&r.classList.contains('retired');}).length;
var dqItems=secOf('cat-dq').items;
function sev(level){return dqItems.filter(function(it){
  return [].slice.call(it.querySelectorAll('.pill')).some(function(p){return (p.textContent||'').trim().toLowerCase()===level;});
}).length;}
var oqItems=secOf('cat-oq').items;
var contra=oqItems.filter(function(it){return it.classList&&it.classList.contains('contra');}).length;
var decItems=secOf('cat-dec').items;
function decBy(st){return decItems.filter(function(it){return statusOf(it)===st;}).length;}

// stakeholders: dedupe owner/sponsor chips, capture role + item involvement
var people={}, order=[];
sections.forEach(function(s){ s.items.forEach(function(it){
  var seen={};
  [].slice.call(it.querySelectorAll('.chip')).forEach(function(c){
    var name=(c.firstChild&&c.firstChild.textContent||'').trim();
    if(!name || name==='TBD') return;
    var roleEl=c.querySelector('.crole'), role=roleEl?roleEl.textContent.trim():'';
    if(!people[name]){people[name]={role:role,items:0};order.push(name);}
    if(role && (!people[name].role||people[name].role.length<role.length)) people[name].role=role;
    if(!seen[name]){people[name].items++;seen[name]=true;}
  });
});});
var roster=order.map(function(nm){return {name:nm,role:people[nm].role,items:people[nm].items};})
  .sort(function(a,b){return b.items-a.items;});

// maturity: of items carrying a definition status, how many confirmed/approved
var defined=0,mature=0;
sections.forEach(function(s){ s.items.forEach(function(it){
  var st=statusOf(it); if(!st) return; defined++; if(st==='approved'||st==='confirmed') mature++;
});});
var pct=defined?Math.round(mature/defined*100):0;

var TILES=[
  {n:total, l:'Catalogue items', s:'tracked &amp; cross-referenced'},
  {n:cnt('cat-us'), l:'Requirements', s:(usItems.length-retired)+' active · '+retired+' retired'},
  {n:cnt('cat-uc'), l:'Use cases', s:'business outcomes'},
  {n:cnt('cat-src'), l:'Source systems', s:'in scope'},
  {n:roster.length, l:'Key stakeholders', s:'named owners / sponsors'},
  {n:dqItems.length, l:'Data-quality flags', s:sev('high')+' high · '+sev('medium')+' medium', a:(sev('high')?'bad':'warn')},
  {n:oqItems.length, l:'Open questions', s:(contra?contra+' contradiction'+(contra>1?'s':''):'to resolve'), a:(contra?'bad':'warn')},
  {n:cnt('cat-dec'), l:'Decisions logged', s:decBy('approved')+' approved · '+decBy('proposed')+' proposed', a:'good'},
];
function initials(nm){var p=nm.split(/\s+/);return ((p[0]||'')[0]||'')+((p[1]||'')[0]||'');}
var dash=document.getElementById('dash');
dash.innerHTML =
  '<div class="dhead">Engagement at a glance <span>· auto-computed from the catalogue</span></div>'
  +'<div class="kpis">'+TILES.map(function(t){
     return '<div class="kpi '+(t.a||'')+'"><div class="num">'+t.n+'</div><div class="lab">'+t.l+'</div>'
       +(t.s?'<div class="sub">'+t.s+'</div>':'')+'</div>';
   }).join('')+'</div>'
  +'<div class="mat"><div class="matrow"><span>Definition maturity</span>'
  +'<span class="matpct">'+mature+' of '+defined+' defined items confirmed / approved · <b>'+pct+'%</b></span></div>'
  +'<div class="bar"><i style="width:'+pct+'%"></i></div></div>'
  +'<div class="stk"><div class="sh">Key stakeholders</div><div class="stkrow">'
  +roster.map(function(p){
     return '<div class="person"><div class="av">'+initials(p.name).toUpperCase()+'</div>'
       +'<div class="pmeta"><div class="pn">'+p.name+'</div><div class="pr">'+(p.role||'stakeholder')+'</div></div>'
       +'<div class="pc">'+p.items+' item'+(p.items===1?'':'s')+'</div></div>';
   }).join('')+'</div></div>';

// total in the sub-bar
var ti=document.getElementById('totItems'); if(ti) ti.textContent=total+' catalogue items';

// ---- scroll-spy ----
function spy(){
  var best=null, bestTop=-1e9;
  heads.forEach(function(h){
    if(h.style.display==='none') return;
    var top=h.getBoundingClientRect().top-130;
    if(top<=0 && top>bestTop){bestTop=top;best=h;}
  });
  if(!best){ for(var i=0;i<heads.length;i++){ if(heads[i].style.display!=='none'){best=heads[i];break;} } }
  links.forEach(function(a){a.classList.remove('active');});
  if(best && secMap[best.id]) secMap[best.id].classList.add('active');
}
window.addEventListener('scroll',spy,{passive:true}); spy();

// ---- back to top ----
var tt=document.getElementById('totop');
window.addEventListener('scroll',function(){tt.classList.toggle('show',window.scrollY>500);},{passive:true});
tt.onclick=function(){window.scrollTo({top:0,behavior:'smooth'});};

// ---- search / filter (section-aware) ----
var q=document.getElementById('q'), clr=document.getElementById('clr'), nores=document.getElementById('nores');
function txt(el){return (el.textContent||'').toLowerCase();}
function show(el,on){el.style.display=on?'':'none';}
function clearSearch(silent){
  q.value=''; clr.style.display='none'; nores.style.display='none';
  dash.style.display='';
  sections.forEach(function(s){
    show(s.h,true); s.nodes.forEach(function(n){show(n,true);}); s.items.forEach(function(it){show(it,true);});
  });
  if(hr && hr.checked) document.querySelectorAll('#storyTable tr.retired').forEach(function(r){r.style.display='none';});
  if(!silent) q.focus();
  spy();
}
clr.onclick=function(){clearSearch();};
q.addEventListener('input',function(){
  var term=q.value.trim().toLowerCase();
  clr.style.display=term?'block':'none';
  if(!term){clearSearch(true);return;}
  dash.style.display='none';
  var any=false;
  sections.forEach(function(s){
    if(!s.hasItems){ show(s.h,false); s.nodes.forEach(function(n){show(n,false);}); return; }
    var vis=0;
    s.items.forEach(function(it){ var hit=txt(it).indexOf(term)>-1; show(it,hit); if(hit) vis++; });
    var on=vis>0; show(s.h,on);
    s.nodes.forEach(function(n){ if(n.id&&n.id.indexOf('item-')===0) return; show(n,on); });
    if(on) any=true;
  });
  nores.style.display=any?'none':'block';
  spy();
});

// ---- deep-link flash for #item-XYZ ----
if(location.hash.indexOf('#item-')===0){
  var dt=document.getElementById(location.hash.slice(1));
  if(dt) setTimeout(function(){dt.classList.add('flash');setTimeout(function(){dt.classList.remove('flash')},1600);},300);
}
