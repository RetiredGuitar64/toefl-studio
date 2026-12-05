import {get, post, el, clear, modal, toast} from "./api.js";

const [bank, prefs] = await Promise.all([get("/api/exams"), get("/api/settings")]);
const settings = prefs.settings;
const names = {READING:"阅读",LISTENING:"听力",WRITING:"写作",SPEAKING:"口语"};
const list = document.getElementById("exam-list");
let page = 0;
const source = document.getElementById("source");
source.value = new URLSearchParams(location.search).get("source") || "";
document.getElementById("fully-keyed").checked = new URLSearchParams(location.search).get("keyed") === "1";

function configure(exam) {
  const scope = el("select", {id:"exam-scope"}, el("option",{value:"full"},exam.source === "xianyu" ? "整份场次题集" : "全科模考"));
  for (const sec of exam.section_order) {
    scope.append(el("option",{value:sec},names[sec]+"单科"));
    if (["READING","LISTENING"].includes(sec)) {
      for (const n of (exam.modules[sec] || [])) scope.append(el("option",{value:sec+"-"+n},names[sec]+" · Module "+n));
    }
  }
  const timer = el("select", {}, el("option",{value:"strict"},"限时 · 到时自动推进"),el("option",{value:"relaxed"},"宽松 · 超时后继续"),el("option",{value:"untimed"},"不限时"));
  timer.value = settings.timing_mode || (settings.strict_mode === false ? "relaxed" : "strict");
  const preset = el("select", {}, ...[["standard","标准模拟"],["hub","TOEFL Hub 风格"],["custom","我的自定义时长"]].map(([v,t])=>el("option",{value:v},t)));
  preset.value = settings.timing_preset || "standard";
  const clock = el("input",{type:"checkbox",checked:settings.show_clock !== false});
  const field = (text,input)=>el("label",{class:"field"},el("span",{},text),input);
  modal({title:exam.title,body:el("div",{class:"grid"},exam.source==="xianyu"?el("p",{class:"small muted"},"同一场次可能收录多个版本。整份练习会依次呈现该日期收录的全部题目。"):null,field("考试范围",scope),field("计时方式",timer),field("时长预设",preset),el("label",{class:"field-inline"},clock,"显示时钟"),el("p",{class:"small muted"},"说明和播放材料期间不扣作答时间。口语题可使用麦克风录音。")),actions:[
    {label:"取消"},{label:"开始考试",kind:"btn-primary",onClick:async()=>{
      const [section,module] = scope.value.split("-");
      try {
        const res = await post("/api/attempts",{exam_id:exam.id,mode:section==="full"?"full":module?"module":"section",section:section === "full" ? null : section,module:module?Number(module):null,timing:{mode:timer.value,preset:preset.value,show_clock:clock.checked}});
        location.assign("/exam/"+res.attempt_id);
      } catch(error) {toast(error.message,"err");return false;}
    }}]});
}
function render() {
  const term = document.getElementById("q").value.trim().toLowerCase();
  const status = document.getElementById("status").value;
  const matches = bank.exams.filter(e=> e.title.toLowerCase().includes(term) && (!source.value || e.source === source.value) &&
    (!document.getElementById("fully-keyed").checked || e.keyed_units===e.objective_units) &&
    (!status || (status==="new"?!e.progress.attempts:status==="submitted"?e.progress.completed:e.progress.last_status==="active")));
  document.getElementById("exam-count").textContent = matches.length+" 套试卷";
  clear(list);
  for (const e of matches.slice(page*12,page*12+12)) {
    const p = e.progress;

    list.append(el("article",{class:"card paper"},
      el("div",{class:"paper-top"},el("span",{class:"paper-id"},e.source_label),el("span",{class:"small muted"},p.last_status==="active"?"进行中":p.completed?"已完成":"未开始")),
      el("h3",{},e.title),el("p",{class:"small muted"},e.question_count+" 道题目 · "+e.section_order.map(s=>names[s]).join("、")),
      el("p",{class:"key-count"},"可判分 "+e.keyed_units+" / "+e.objective_units+" 个客观评分单位"),
      el("div",{class:"row"},el("button",{class:"btn btn-primary btn-sm",onclick:()=>configure(e)},"配置考试"),
        e.source==="xianyu" && list.dataset.materials==="1"?el("a",{class:"btn btn-sm",href:"/library/xianyu?date="+e.id.slice(7)},"原卷资料"):null,
        p.last_attempt_id?el("a",{class:"btn btn-sm",href:(p.last_status==="active"?"/exam/":"/report/")+p.last_attempt_id},p.last_status==="active"?"继续作答":"上次报告"):null)));
  }
  if (!matches.length) list.append(el("p",{class:"empty"},"当前条件下没有试卷。"));
  const pager=clear(document.getElementById("pager")), pages=Math.ceil(matches.length/12);
  if (pages>1) [ ["上一页",-1],["下一页",1] ].forEach(([label,delta],i)=>{
    if(i) pager.append(el("span",{},(page+1)+" / "+pages));
    pager.append(el("button",{class:"btn btn-sm",disabled:page+delta<0||page+delta>=pages,onclick:()=>{page+=delta;render();list.scrollIntoView({block:"start"});}},label));
  });
}
for(const id of ["q","status","fully-keyed","source"]) document.getElementById(id).addEventListener("input",()=>{page=0;const url=new URL(location.href);if(source.value)url.searchParams.set("source",source.value);else url.searchParams.delete("source");history.replaceState(null,"",url);render();});
render();
