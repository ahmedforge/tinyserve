"use strict";
const $ = id => document.getElementById(id);
const label = (id, value) => $(id).textContent = value;
const press = (id, yes) => $(id).setAttribute("aria-pressed", String(yes));
const colors = ["#ff986a", "#c1fa72"];
const seconds = ms => (ms / 1000).toFixed(2) + " s";
const latency = ms => ms == null ? "—" : ms < 1000 ? Math.round(ms) + " ms" : seconds(ms);
const duration = time => "00:" + (time / 1000).toFixed(1).padStart(4, "0");
let trace, cursor = 0, tenant = "beta", policy = 1, selected = -1, boxes = [];
let controller, animation, speed = 1, provenance = "Recorded run";
const stamp = t => t != null && t <= cursor;
const wait = (row, i) => stamp(row.first[i]) ? row.first[i] - row.at : null;
const requests = () => trace.rows.filter(r => r.tenant === tenant && r.at <= cursor);

function surface(id) {
  const el = $(id), width = el.clientWidth, height = el.clientHeight;
  const ratio = devicePixelRatio || 1;
  if (el.width !== Math.round(width * ratio) || el.height !== Math.round(height * ratio)) {
    el.width = Math.round(width * ratio);
    el.height = Math.round(height * ratio);
  }
  const ctx = el.getContext("2d");
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  ctx.font = "11px Consolas, monospace";
  ctx.textBaseline = "middle";
  return [ctx, width, height];
}

function line(c, x, y, x2, y2, color, width = 1) {
  c.beginPath();
  c.moveTo(x, y);
  c.lineTo(x2, y2);
  c.strokeStyle = color;
  c.lineWidth = width;
  c.stroke();
}

function tooltip(id, value, x, y) {
  const tip = $(id);
  tip.hidden = !value;
  if (!value) return;
  tip.textContent = value;
  const right = tip.parentElement.clientWidth - tip.offsetWidth;
  tip.style.left = Math.max(0, x + 14 > right ? x - tip.offsetWidth - 14 : x + 14) + "px";
  tip.style.top = Math.max(0, y - tip.offsetHeight / 2) + "px";
}

function plot(rows) {
  const [c,w,h] = surface("chart");
  const x0 = 37, x1 = w - 12, y0 = 12, y1 = h - 36;
  const total = tenant === "beta" ? 32 : 88;
  const x = j => x0 + j * (x1 - x0) / (total - 1);
  const max = Math.max(1, ...rows.flatMap(r => [wait(r,0), wait(r,1)]));
  const step = [250,500,1000,2000,3000,5000,10000,15000].find(n => n * 4 >= max);
  const y = ms => y1 - ms / (step * 4) * (y1 - y0);
  c.fillStyle = "#aab5ae";
  c.textAlign = "right";
  for (let k = 0; k <= 4; ++k) {
    const v = k * step;
    line(c,x0,y(v),x1,y(v),"#38423e");
    c.fillText(v/1000 + "s", x0 - 8, y(v));
  }
  const stride = total / (w < 460 ? 4 : 8);
  c.textAlign = "center";
  for (let j = 0; j < total; ++j) {
    if (j && (j+1) % stride) continue;
    c.fillText(j+1,x(j),y1+14);
    c.setLineDash([2,5]);
    line(c,x(j),y0,x(j),y1,"#425049");
    c.setLineDash([]);
  }
  c.fillText("Request in arrival order",(x0+x1)/2,h-5);
  // Vertical links connect the same request across engines.
  rows.forEach((r,j) => {
    const a = wait(r,0), b = wait(r,1);
    if (a != null && b != null) line(c,x(j),y(a),x(j),y(b),"#617269",1);
    else if (a == null || b == null) line(c,x(j),y1-2,x(j),y1+2,"#a1afa5");
  });
  for (const i of [0,1]) {
    rows.forEach((r,j) => {
      const v = wait(r,i);
      if (v == null) return;
      const prev = j ? wait(rows[j-1],i) : null;
      if (prev != null) line(c,x(j-1),y(prev),x(j),y(v),colors[i],1.9);
      const size = j === selected ? 5 : Math.min(3.5, Math.max(1.5,(x1-x0)/total/3));
      c.fillStyle = colors[i];
      if (!i) c.fillRect(x(j)-size,y(v)-size,2*size,2*size);
      else {
        c.beginPath(); c.arc(x(j),y(v),size,0,Math.PI*2); c.fill();
      }
    });
  }
  const r = rows[selected];
  if (r) {
    line(c,x(selected),y0,x(selected),y1,"#f5f5ef80");
    const value = i => latency(wait(r,i));
    tooltip("tip","Request " + (selected+1) + " · " + tenant + "\nFIFO  " + value(0) +
      "\nFair  " + value(1), x(selected),h/2);
  } else $("tip").hidden = true;
}

function historyPlot() {
  const [c,w,h] = surface("history");
  const left = 22, width = w-left-16, dy = (h-24)/8;
  const limit = Math.max(8000,trace.ms);
  const x = t => left + t/limit*width;
  for (let i = 0; i < 8; i++) {
    c.fillStyle = "#626e67";
    c.fillText(i+1, 1, (i+.5)*dy);
    c.fillStyle = "#e1e4dc";
    c.fillRect(left,i*dy,width,dy-2);
  }
  const active = trace.rows.filter(r => stamp(r.first[policy]))
    .sort((a,b) => a.first[policy]-b.first[policy] || a.end[policy]-b.end[policy]);
  const free = Array(8).fill(0);
  boxes = [];
  for (const r of active) {
    const start = r.first[policy], end = r.end[policy] ?? Infinity;
    const lane = free.findIndex(t => t <= start);
    if (lane < 0) continue;
    free[lane] = end;
    const a = x(start), b = x(Math.min(end,cursor)), top = lane*dy;
    c.fillStyle = r.tenant === "beta" ? "#7888f9" : "#52645f";
    c.fillRect(a,top,Math.max(1,b-a-1),dy-2);
    boxes.push({a,b,top,bottom:top+dy,r});
  }
  c.textAlign = "center"; c.fillStyle = "#626e67";
  const ticks = w < 500 ? 4 : 8;
  for(let i = 0; i <= ticks; i++) {
    const t = limit*i/ticks;
    c.fillText(Number((t/1000).toFixed(1))+"s",x(t),h-9);
  }
  line(c,x(cursor),0,x(cursor),h-24,"#131a15",1.5);
  const complete = active.filter(r => stamp(r.end[policy])).length;
  label("count",complete + " / 120 complete");
  label("caption",policy ? "Fair rotation gives the next waiting tenant a turn when a slot opens." :
    "FIFO takes the oldest waiting request, even when one tenant fills the queue.");
}

function metrics(rows) {
  const values = [0,1].map(i => {
    const samples = rows.map(r => wait(r,i)).filter(v => v != null).sort((a,b)=>a-b);
    const p95 = samples[Math.ceil(.95*samples.length)-1];
    label(i ? "fair" : "fifo", latency(p95));
    label("n"+i, samples.length + " / " + (tenant === "beta" ? 32 : 88) + " measured");
    return p95;
  });
  const [a,b] = values;
  const diff = a && b != null ? Math.round(100*(b-a)/a) : null;
  label("delta",!trace.done || cursor < trace.ms ? "Partial results · first tokens only" :
    diff == null ? "Waiting for both engines" : diff === 0 ? "Similar p95 latency" :
    Math.abs(diff)+"% "+(diff<0?"lower":"higher")+" with rotation");
}

function render() {
  if (!trace) return;
  const rows = requests();
  metrics(rows); plot(rows); historyPlot();
  $("seek").max = Math.max(1, Math.ceil(trace.ms));
  $("seek").value = Math.round(cursor);
  $("seek").style.setProperty("--pos", 100*cursor/(trace.ms || 1)+"%");
  $("seek").setAttribute("aria-valuetext",seconds(cursor));
  label("elapsed",duration(cursor));
  label("source",controller?"Live run":animation?"Replay":provenance);
  const action = animation ? "Pause" : cursor >= trace.ms ? "Replay" : "Play";
  $("play").title = action;
  $("play").setAttribute("aria-label",action);
  $("play").classList.toggle("playing",!!animation);
}
function stopPlayback() {
  cancelAnimationFrame(animation);
  animation = null;
}
$("play").onclick = () => {
  if (!trace || controller) return;
  if (animation) { stopPlayback(); render(); return; }
  if (cursor >= trace.ms) cursor = 0;
  let last = performance.now();
  function tick(now) {
    cursor = Math.min(trace.ms, cursor + (now-last)*speed);
    last = now;
    animation = cursor < trace.ms ? requestAnimationFrame(tick) : null;
    render();
  }
  animation = requestAnimationFrame(tick);
};
$("seek").oninput = () => {
  stopPlayback();
  cursor = Math.min(trace.ms,Number($("seek").value));
  render();
};
$("speed").onclick = () => {
  speed = speed === 2 ? .5 : speed*2;
  label("speed",speed+"×");
};
for(const name of ["alpha","beta"]) $(name).onclick = () => {
  tenant = name; selected = -1;
  for (const n of ["alpha","beta"]) press(n,n === tenant);
  render();
};
for(const [i,name] of ["fifoView","fairView"].entries()) $(name).onclick = () => {
  policy = i;
  press("fifoView",i===0); press("fairView",i===1);
  render();
};
$("chart").onpointermove = e => {
  if (!trace) return;
  const idx = Math.round((e.offsetX-37)/($("chart").clientWidth-49)*(tenant==="beta"?31:87));
  selected = Math.max(0,Math.min(requests().length-1,idx));
  plot(requests());
};
$("chart").onkeydown = e => {
  if (!trace || !["ArrowLeft","ArrowRight","Escape"].includes(e.key)) return;
  e.preventDefault();
  selected = e.key==="Escape"?-1:Math.max(0,Math.min(requests().length-1,selected+(e.key==="ArrowLeft"?-1:1)));
  plot(requests());
};
$("chart").onpointerleave = $("chart").onblur = () => {selected=-1; if(trace) plot(requests())};
$("history").onpointermove = e => {
  const box = boxes.find(b=>b.a<=e.offsetX && e.offsetX<=b.b && b.top<=e.offsetY && e.offsetY<b.bottom);
  tooltip("laneTip",box ? box.r.tenant+" · first token "+latency(wait(box.r,policy)) : "",e.offsetX,e.offsetY);
};
$("history").onpointerleave = () => $("laneTip").hidden = true;
window.addEventListener("resize",render);

function controls() {
  document.body.classList.toggle("live",!!controller);
  label("runText",controller?"Stop run":"Run live");
  for (const name of ["seek","play","speed"]) $(name).disabled = !!controller || !trace;
}
function showError(message) {
  label("error", message);
  $("error").hidden = false;
}
async function run() {
  if (controller) { controller.abort(); return; }
  stopPlayback();
  controller = new AbortController();
  controls();
  $("error").hidden = true;
  $("access").open = false;
  selected = -1;
  let started = false;
  try {
    const response = await fetch("/ui/fairness/run",{method:"POST",signal:controller.signal,
      headers:{"X-API-Key":$("key").value.trim()}});
    if (!response.ok) throw Error((await response.json()).detail);
    const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
    let buffer = "";
    while(true) {
      const {done,value} = await reader.read();
      if(done) break;
      buffer += value;
      const lines = buffer.split("\n"); buffer = lines.pop();
      for(const line of lines) {
        const frame = JSON.parse(line);
        if(frame.error) throw Error(frame.error);
        started = true;
        trace = frame; cursor = trace.ms;
        render();
      }
    }
    if(!started || !trace.done) throw Error("Stream closed early. Try another run.");
  } catch(error) {
    if(error.name !== "AbortError") showError(error.message);
  } finally {
    if(started) provenance = trace.done ? "Run complete" : "Stopped";
    controller = null;
    controls(); render();
  }
}
$("run").onclick = run;
async function init() {
  controls();
  $("run").disabled = true;
  try {
    trace = await (await fetch("/ui/assets/sample.json")).json();
    cursor = trace.ms;
    render();
  } catch {
    showError("Could not load the recorded run. Start a live comparison.");
  } finally {
    $("run").disabled = false;
    controls();
  }
}
init();
