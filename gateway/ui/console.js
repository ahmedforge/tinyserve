"use strict";
const $ = id => document.getElementById(id), text = (id, value) => $(id).textContent = value;
const pad = (n, width=4) => String(n).padStart(width,"0"), pct = x => (100*x).toFixed(1)+"%";
const map = $("map"), reduced = matchMedia("(prefers-reduced-motion: reduce)");
const lime = "#b6f46b", history60 = [], changes = new Map(), charts = document.querySelectorAll("#signals canvas");
let view, grid, hover = -1, frame, paused = false, editing = false, pending = false;
const node = (tag, content="", cls="") => {
  const el = document.createElement(tag); el.className = cls; el.textContent = content; return el;
};
function surface(canvas) {
  const w = canvas.clientWidth, h = canvas.clientHeight, d = devicePixelRatio || 1;
  if (canvas.width !== Math.round(w*d) || canvas.height !== Math.round(h*d)) {
    canvas.width = Math.round(w*d); canvas.height = Math.round(h*d);
  }
  const c = canvas.getContext("2d"); c.setTransform(d,0,0,d,0,0); c.clearRect(0,0,w,h);
  return [c,w,h];
}
function ownerColor(id) {
  return id == null ? "#787f79" : "hsl("+(82+id*13%23)+" 69% "+(49+id*11%26)+"%)";
}
function drawMap(now=performance.now()) {
  if (!view) return;
  cancelAnimationFrame(frame);
  const [c,w,h] = surface(map), n = view.blocks.length;
  const cols = Math.min(n, w < 480 ? 16 : 32), rows = Math.ceil(n/cols);
  const dx = (w-35)/cols, dy = (h-20)/rows;
  grid = {cols,dx,dy};
  c.font = "10px monospace"; c.textBaseline = "middle"; c.fillStyle = "#939b93";
  const hex = x => x.toString(16).toUpperCase().padStart(2,"0");
  for (let x=0;x<cols;x+=dx<17?2:1) c.fillText(hex(x),35+x*dx+dx/2-7,9);
  for (let y=0;y<rows;y++) c.fillText(hex(y*cols),1,20+(y+.5)*dy);
  for (const b of view.blocks) {
    const i = b.id, x = Math.round(35+i%cols*dx), y = Math.round(20+Math.floor(i/cols)*dy);
    const a = Math.max(1,Math.floor(dx)-3), z = Math.max(1,Math.floor(dy)-3), change = changes.get(i);
    const fade = change ? Math.max(0,1-(now-change.at)/300) : 0;
    if (!fade || reduced.matches) changes.delete(i);
    const free = b.state==="free", shared = b.state==="shared";
    c.fillStyle = ownerColor(b.owner);
    if (!free && !shared) c.fillRect(x,y,a,z);
    if (shared) {
      c.save(); c.beginPath(); c.rect(x,y,a,z); c.clip(); c.strokeStyle = lime;
      c.beginPath(); for(let j=-z;j<a;j+=5){c.moveTo(x+j,y+z);c.lineTo(x+j+z,y)} c.stroke(); c.restore();
    }
    if (fade && !reduced.matches) {
      c.globalAlpha = fade; c.fillStyle = free ? change.color : "#fff"; c.fillRect(x,y,a,z); c.globalAlpha = 1;
    }
    if (free || shared || hover===i) {
      c.strokeStyle = hover===i ? "#fff" : shared ? lime : "#424943";
      c.strokeRect(x+.5,y+.5,a-1,z-1);
    }
  }
  if (changes.size) frame = requestAnimationFrame(drawMap);
  const b = view.blocks[hover];
  $("tip").hidden = !b;
  if (b) text("tip","Block "+b.id+"   ·   "+b.state+"\nOwner "+(b.owner??(b.prefix_hash?"cache":"—"))+
    "   ·   Refs "+b.ref_count+"\nPrefix "+(b.prefix_hash??"—"));
}
map.onpointermove = e => {
  if (!grid) return;
  const {dx,dy,cols} = grid, x = Math.floor((e.offsetX-35)/dx), y = Math.floor((e.offsetY-20)/dy);
  hover = x<0 || x>=cols || y<0 ? -1 : y*cols+x;
  $("tip").style.left = Math.max(0,Math.min(e.offsetX+14,map.clientWidth-235))+"px";
  $("tip").style.top = (e.offsetY>95 ? e.offsetY-83 : e.offsetY+14)+"px"; drawMap();
};
map.onpointerleave = () => {hover=-1;drawMap()};
function bar(fraction, cls="") {
  const outer = node("div","",cls), fill = node("b");
  fill.style.width = pct(Math.min(1,fraction)); outer.append(fill); return outer;
}
function lanes() {
  const active = view.running, slots = view.max_batch_size;
  text("running",active.length+" / "+slots+" active");
  const rows = [];
  for (let i=0;i<slots;i++) {
    const s = active[i], row = node("div","","lane"+(s?"":" idle")), track = node("div","","track");
    track.append(bar(s ? s.prefilled/(s.prompt_size||1) : 0),bar(s ? s.generated/s.target : 0));
    row.append(node("span",s?"#"+pad(s.id):"—"),node("span",s?s.tenant:"idle"),
      node("span",s?"P"+s.priority:"—"),track,node("span",s?s.generated+"/"+s.target:"—"));
    if (s) row.title = s.phase+" · "+s.tenant;
    rows.push(row);
  }
  $("lanes").replaceChildren(...rows);
  const victim = view.events.findLast(e=>e.type==="preempted" && view.step-e.step<50);
  if(victim && active.length<slots) {
    const marker=rows[active.length]; marker.className="lane warn";
    marker.replaceChildren(node("span","#"+pad(victim.id)),node("span","dropped"),node("span","×"),node("span","preempted"));
  }
  $("preempt").className = "push"+(victim?" warn":"");
  text("preempt",victim?"× #"+victim.id+" preempted":view.stats.preemptions+" preemptions");
}
function tenants() {
  const rows = view.tenants.map(t=>{
    const row = node("tr"); row.append(node("td",t.name));
    for(const k of ["rps","tpm"]) {
      const limit = t[k+"_limit"], cell = node("td",t[k]+" / "+limit);
      cell.append(bar(t[k]/limit)); row.append(cell);
    }
    row.append(node("td",t.limited,t.limited?"warn":""),node("td",t.position??"—")); return row;
  });
  $("tenants").replaceChildren(...rows); text("waiting",view.waiting.length+" waiting");
  text("pending",view.waiting.items.slice(0,16).map(r=>"#"+pad(r.id)+" "+r.tenant).join("  ›  ") || "No requests waiting");
}
function plot() {
  const now = performance.now();
  charts.forEach((el,i)=>{
    const [c,w,h] = surface(el), keys = [["p95","p50"],["tps"],["kv"],["hits"]][i];
    const max = i>1 ? 1 : Math.max(1,...history60.flatMap(s=>keys.map(k=>s[k]||0)))*1.1;
    c.fillStyle="#303531";
    for(let x=0;x<=4;x++) c.fillRect(Math.round(w*x/4),0,1,h);
    for(let y of [1,Math.floor(h/2),h-1]) c.fillRect(0,y,w,1);
    keys.forEach(key=>{
      c.strokeStyle = key==="p95"?"#adb5ac":lime; c.lineWidth=1.5; c.beginPath();
      for(const s of history60) c.lineTo(w*(1-(now-s.at)/60000),h-2-(h-4)*(s[key]??0)/max);
      c.stroke();
    });
  });
}
function signals() {
  const s=view.stats, kv=s.used_blocks/(s.total_blocks||1);
  const hits=s.prefix_hit_blocks/(s.prefix_hit_blocks+s.prefix_miss_blocks||1);
  const {p50,p95,tps}=view.signals, at=performance.now();
  history60.push({at,p50,p95,tps,kv,hits});
  while(history60[0].at<at-60000) history60.shift();
  text("ttft",p50==null?"— / — ms":p50.toFixed(1)+" / "+p95.toFixed(1)+" ms");
  text("tps",tps+" tok/s"); text("kv",pct(kv)); text("hits",pct(hits)); plot();
}
function log() {
  if (paused || !view.events.length) return;
  const box=$("log"), follow=box.scrollHeight-box.clientHeight-box.scrollTop<5;
  const lines=[];
  for(const e of view.events) {
    const last=lines.at(-1);
    if(last && last.type===e.type && last.step===e.step && last.id===e.id && last.reason===e.reason && last.tenant===e.tenant) last.count++;
    else lines.push({...e,count:1});
  }
  box.replaceChildren(...lines.map(e=>{
    const line=node("div",pad(e.step,6)+"   "), warn=["preempted","rejected"].includes(e.type);
    line.append(node("span",e.type.toUpperCase().padEnd(12),warn?"warn":e.type==="cache_hit"?"accent":""),
      node("strong",e.id==null?(e.tenant||"unknown")+" · "+e.reason:"#"+pad(e.id)),e.count>1?"  ×"+e.count:"");
    return line;
  }));
  if(follow) box.scrollTop=box.scrollHeight;
}
$("pause").onclick=()=>{paused=!paused;text("pause",paused?"Resume":"Pause");if(!paused){log();$("log").scrollTop=$("log").scrollHeight}};
const feed=new EventSource("/ui/stream");
feed.onerror=()=>{text("status","Reconnecting");$("status").className="warn";$("demo").disabled=true};
feed.onmessage=event=>{
  const next=JSON.parse(event.data), counts={free:0,owned:0,shared:0};
  for(const b of next.blocks) {
    counts[b.state]++;
    const old=view?.blocks[b.id];
    if(old && !reduced.matches && (old.state!==b.state || old.owner!==b.owner))
      changes.set(b.id,{at:performance.now(),color:ownerColor(old.owner)});
  }
  view=next; text("status","Live");$("status").className="live";text("step",pad(view.step,6));
  text("used",view.stats.used_blocks+" / "+view.blocks.length+" used");
  for(const key in counts) text(key,counts[key]);
  if(!pending) {
    const on=view.demo.running;
    text("demo",on?"Stop demo":"Start demo"); $("demo").classList.toggle("on",on); $("demo").disabled=false;
    if(!editing) {$("rate").value=view.demo.rate;text("rateValue",view.demo.rate+" req/s")}
    for(const id of ["static","continuous"]) $(id).setAttribute("aria-pressed",view.mode===id);
  }
  if(!busy) $("send").disabled=false;
  drawMap();lanes();tenants();signals();log();
};
window.onresize=()=>{drawMap();plot()};
const headers=()=>({"Content-Type":"application/json","X-API-Key":$("key").value.trim()});
async function control(action,mode=view?.mode) {
  if(!view || pending) return;
  pending=true; $("demo").disabled=true; $("error").hidden=true;
  try {
    const response=await fetch("/ui/demo/"+action,{method:"POST",headers:headers(),
      body:JSON.stringify({rate:Number($("rate").value),mode})});
    if(!response.ok) throw Error((await response.json()).detail);
  } catch(e) {text("error",e.message);$("error").hidden=false}
  finally {pending=false;editing=false}
}
$("demo").onclick=()=>control(view.demo.running?"stop":"start");
$("rate").oninput=()=>{editing=true;text("rateValue",$("rate").value+" req/s")};
$("rate").onchange=()=>control("configure");
for(const mode of ["continuous","static"]) $(mode).onclick=()=>control("configure",mode);
let busy=false;
$("prompt").onkeydown=e=>{if(e.key==="Enter" && !e.shiftKey && !e.isComposing){e.preventDefault();if(!busy && view) e.target.form.requestSubmit()}};
document.querySelector("form").onsubmit=async e=>{
  e.preventDefault(); if(busy || !view) return;
  busy=true; $("send").disabled=true; text("output","");text("latency","Waiting for first token…");
  const start=performance.now(), prompt=($("prefix").checked?view.prefix:"")+$("prompt").value;
  let buffer="",first,count=0;
  try {
    const response=await fetch("/v1/completions",{method:"POST",headers:headers(),
      body:JSON.stringify({prompt,stream:true,max_tokens:128,priority:Number($("priority").value)})});
    if(!response.ok) throw Error(response.status+" · "+(await response.json()).detail);
    const reader=response.body.pipeThrough(new TextDecoderStream()).getReader();
    while(true) {
      const {done,value}=await reader.read(); if(done) throw Error("Stream closed early");
      buffer+=value;
      const frames=buffer.split("\n\n"); buffer=frames.pop();
      for(const line of frames) {
        if(line==="data: [DONE]") return;
        const data=JSON.parse(line.slice(6)); if(data.error) throw Error(data.error);
        const token=data.choices[0].text; if(!token) continue;
        const now=performance.now(); first??=now;count++;
        $("output").append(token);$("output").scrollTop=$("output").scrollHeight;
        const rate=now>first?Math.round((count-1)*1000/(now-first)):"—";
        text("latency","TTFT "+Math.round(first-start)+" ms  ·  "+rate+" tok/s");
      }
    }
  } catch(err) {text("latency","Request failed");$("output").append(err.message)}
  finally {busy=false;$("send").disabled=false}
};
