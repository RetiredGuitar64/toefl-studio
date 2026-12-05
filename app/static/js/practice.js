import {get,post,el,toast} from "./api.js";
const $ = id => document.getElementById(id);
const [catalog, library, pref] = await Promise.all([get("/api/practice/catalog"), get("/api/exams"), get("/api/settings")]);
const settings = pref.settings, params = new URLSearchParams(location.search);
const tasks = new Map(catalog.tasks.map(t=>[t.slug,t]));
let task = tasks.get(params.get("task")) || catalog.tasks[0];
let generation = 0;
for(const exam of library.exams) $("exam").append(el("option",{value:exam.id},exam.title+" · "+exam.source_label));
$("timing").value=settings.timing_mode || (settings.strict_mode==null?"untimed":settings.strict_mode?"strict":"relaxed");
$("preset").value=settings.timing_preset || "standard";
$("pause").checked=settings.pause_allowed!==false;
$("show-clock").checked=settings.show_clock!==false;
$("instant").checked=settings.instant_feedback??true;
$("scope").value=["all","wrong","unseen","keyed"].includes(params.get("scope"))?params.get("scope"):"all";
$("bookmarked").checked=params.get("bookmarked")==="1";
function spec() {
  return {mode:"practice",task_type:task.slug,count:Number($("count").value),order:$("order").value,
    scope:$("scope").value,exam_id:$("exam").value,module:Number($("module").value)||null,bookmarked:$("bookmarked").checked,
    timing:{mode:$("timing").value,preset:$("preset").value,show_clock:$("show-clock").checked,pause_allowed:$("pause").checked,instant_feedback:$("instant").checked&&!$("instant").disabled}};
}
async function preview() {
  const version=++generation;
  $("start").disabled=true;
  if (!$("count").checkValidity()) {$("preview").textContent="请输入 1 至 100 的题数。";return;}
  try {
    const res=await post("/api/practice/preview",spec());
    if(version!==generation)return;
    $("start").disabled=!res.questions;
    $("preview").textContent=res.questions?"本次约 "+res.groups+" 组、"+res.questions+" 题。共享材料按题组抽取。":"当前范围没有可练题目，请调整筛选。";
    if (res.questions && task.section==="READING" && $("timing").value!=="untimed") {
      const seconds=res.estimated_seconds;
      $("preview").textContent+=" 预计练习用时 "+Math.floor(seconds/60)+" 分 "+(seconds%60)+" 秒，按篇计时。";
    }
  } catch(err){if(version===generation)$("preview").textContent=err.message;}
}
function choose() {
  document.querySelectorAll("[data-task]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.task===task.slug)));
  $("chosen").textContent=task.zh;
  const subjective=["email","academic_discussion","interview","listen_repeat"].includes(task.slug);
  $("availability").textContent=task.available+" 道题 · "+(subjective?"交卷后对照参考内容自评":task.keyed+" 道可自动判分");
  $("instant").disabled=subjective;
  $("scope").querySelector('[value="keyed"]').disabled=subjective;
  if(subjective && $("scope").value==="keyed")$("scope").value="all";
  preview();
}
document.querySelectorAll("[data-task]").forEach(b=>b.addEventListener("click",()=>{task=tasks.get(b.dataset.task);choose();}));
$("practice-config").addEventListener("input",preview);
$("practice-config").addEventListener("submit",async event=>{
  event.preventDefault(); if($("start").disabled)return;
  $("start").disabled=true;
  try {const res=await post("/api/attempts",spec());location.assign("/exam/"+res.attempt_id);}
  catch(err){toast(err.message,"err");preview();}
});
choose();
