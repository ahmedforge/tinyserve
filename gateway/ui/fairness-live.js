"use strict";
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
