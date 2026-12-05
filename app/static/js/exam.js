import "./common.js";
import { get, post, el, clear, toast, fmtDuration, confirmDialog, uid, modal } from "./api.js";
import { Countdown } from "./timer.js";
import { renderStep } from "./renderers/index.js";
import { originLabel } from "./origin.js";

const id = document.body.dataset.attempt;
const url = "/api/attempts/" + id;
const $ = key => document.getElementById(key);
const taskNames = {
  complete_words: "Complete the Words", daily_life: "Read in Daily Life", academic_passage: "Read an Academic Passage",
  choose_response: "Listen and Choose a Response", conversation: "Listen to a Conversation",
  announcement: "Listen to an Announcement", academic_talk: "Listen to an Academic Talk",
  build_sentence: "Build a Sentence", email: "Write an Email", academic_discussion: "Write for an Academic Discussion",
  listen_repeat: "Listen and Repeat", interview: "Take an Interview"
};
const timingNames = { strict: "严格倒计时", relaxed: "超时可继续", untimed: "不限时" };
const sectionNames = { READING: "Reading", LISTENING: "Listening", WRITING: "Writing", SPEAKING: "Speaking" };
const draftKey = "toefl-drafts-" + id;
const pointerKey = "toefl-position-" + id;
function readSession(key) {
  try { return JSON.parse(sessionStorage.getItem(key)) || {}; } catch { return {}; }
}
function writeSession(key, data) {
  try { sessionStorage.setItem(key, JSON.stringify(data)); } catch { /* server autosave remains available */ }
}
const drafts = readSession(draftKey);
const pointers = readSession(pointerKey);
let state, view, saveTimer, flight;
let moving = false;
let events = Promise.resolve();
let sequence = Date.now();
const current = () => state.steps[state.current.pos];
const moduleSteps = () => state.steps.filter(s => s.module_key === current().module_key);
const answered = qid => Boolean(state.answers[qid] && state.answers[qid].status !== "empty");
const questions = steps => steps.flatMap(s => s.qids);
const pending = steps => questions(steps).filter(qid => !answered(qid)).length;
const countdown = new Countdown({ onExpire: () => {
  if (!moving) transition("item_timeout", { sid: current().sid });
} }).attach($("timer"));

function setState(next) {
  const answers = Object.assign(state?.answers || {}, next.answers);
  for (const [qid, entry] of Object.entries(drafts)) {
    if (next.steps[next.current.pos].qids.includes(qid)) {
      answers[qid] = { ...answers[qid], payload: entry.payload, status: state?.answers[qid]?.status || "answered" };
    }
  }
  state = { ...next, answers };
  if (state.attempt.status === "submitted") {
    countdown.stop();
    writeSession(draftKey, {});
    location.replace("/report/" + id);
    return false;
  }
  return true;
}

function save(qid, payload, { debounce = 400 } = {}) {
  sequence = Math.max(sequence + 1, Date.now());
  drafts[qid] = { payload, seq: sequence };
  writeSession(draftKey, drafts);
  const hasResponse = payload.label || payload.text?.trim() || payload.answered ||
    payload.blanks?.some(Boolean) || payload.order?.length;
  state.answers[qid] = { ...state.answers[qid], payload, status: hasResponse ? "answered" : "empty" };
  $("saved").textContent = "正在保存…";
  clearTimeout(saveTimer);
  if (debounce === 0) return flush();
  saveTimer = setTimeout(flush, debounce);
}

async function flush() {
  clearTimeout(saveTimer);
  if (flight) return flight;
  flight = (async () => {
    while (Object.keys(drafts).length) {
      const qid = Object.keys(drafts)[0];
      const entry = drafts[qid];
      try {
        const result = await post(url + "/answer", {
          question_id: qid, payload: entry.payload, seq: entry.seq, include_state: false
        });
        if (entry === drafts[qid]) {
          state.answers[qid] = { ...state.answers[qid], status: result.status, detail: result.detail,
            correct: result.correct, units_correct: result.units_correct, units_total: result.units_total };
          delete drafts[qid];
          writeSession(draftKey, drafts);
          if (visibleQuestion() === qid && result.correct !== undefined && result.status !== "empty") {
            view?.onInstantFeedback?.(result);
            showFeedback();
          }
        }
      } catch (err) {
        if (err.status === 409 && err.message.includes("时间已结束")) {
          delete drafts[qid];
          writeSession(draftKey, drafts);
          toast("时间已到，已保留截止前保存的作答。");
          continue;
        }
        $("saved").textContent = "尚未保存";
        toast(err.message, "err");
        return false;
      }
    }
    $("saved").textContent = "已保存";
    return true;
  })();
  try { return await flight; } finally { flight = null; }
}

function sendEvent(type, payload, expectedSid = current().sid) {
  const request = events.then(async () => {
    if (state.attempt.status !== "active" || expectedSid !== current().sid) return null;
    const response = await post(url + "/event", {
      type, payload: { ...payload, expected_sid: expectedSid }, idem_key: uid()
    });
    return setState(response.state) ? response : null;
  });
  events = request.catch(() => {});
  return request;
}

async function transition(type, payload = {}, sid = current().sid) {
  if (moving || sid !== current().sid) return;
  moving = true;
  $("body").inert = true;
  try {
    if (await view?.beforeLeave?.() === false || !await flush()) return;
    const response = await sendEvent(type, payload, sid);
    $("body").inert = false;
    if (response) display();
  } catch (err) {
    toast(err.message, "err");
    if (err.status === 409) {
      const refreshed = await get(url);
      if (setState(refreshed.state)) display();
    }
  } finally {
    moving = false;
    $("body").inert = false;
    if (countdown.expired && state.attempt.status === "active" && type !== "item_timeout") {
      setTimeout(() => transition("item_timeout", { sid: current().sid }), 0);
    }
  }
}

function visibleQuestion() {
  return view?.currentQuestionId || current().qids[0];
}

function showFeedback() {
  const record = state.answers[visibleQuestion()];
  const feedback = $("feedback");
  feedback.hidden = !state.practice || !state.timing.instant_feedback ||
    !record || record.status === "empty" || record.correct == null;
  if (current().task_type === "complete_words" || current().task_type === "build_sentence") {
    feedback.hidden ||= !view?.responseComplete?.();
  }
  if (!feedback.hidden) {
    feedback.textContent = record.correct ? "回答正确" : "本题得分 " + record.units_correct + " / " + record.units_total;
  }
}

function header() {
  const step = current();
  const scope = moduleSteps();
  $("sec-label").textContent = sectionNames[step.section] + " · " + taskNames[step.task_type];
  $("sub-label").textContent = state.attempt.title + " · " + (state.practice ? "专项练习" : "Module " + step.module)
    + " · 题组 " + (scope.indexOf(step) + 1) + " / " + scope.length;
  $("source-label").textContent = state.current.entered ? originLabel(state.items[visibleQuestion()]?.origin) : "";
  $("next-btn").disabled = step.section === "LISTENING" && !state.practice && !state.current.clock.started;
  $("prev-btn").disabled = !view?.hasPreviousQuestion && !state.steps[step.pos - 1]?.can_jump;
  $("prev-btn").textContent = view?.hasPreviousQuestion ? "上一题" : "上一组";
  const last = step.pos === scope.at(-1).pos;
  $("next-btn").textContent = view?.hasNextQuestion ? "下一题" : last ? (step.pos === state.steps.length - 1 ? "完成作答" : "完成模块") : "下一组";
  $("timing-btn").textContent = timingNames[state.timing.mode] + " ▾";
  $("mark-btn").setAttribute("aria-pressed", String(state.marks.includes(step.sid)));
  $("mark-btn").textContent = state.marks.includes(step.sid) ? "已标记" : "标记";
  $("pause-btn").hidden = !state.timing.pause_allowed || !state.current.clock.started;
}

function display() {
  view?.cleanup?.();
  view = null;
  clear($("body"));
  clear($("overlay-host"));
  document.querySelectorAll(".drawer-host, body > .modal-host").forEach(node => node.remove());
  $("feedback").hidden = true;
  countdown.stop();
  header();
  if (!state.current.entered) { intro(); return; }
  countdown.sync(state.current.clock, state.timing);
  if (state.current.clock.paused) {
    showPanel("练习已暂停", el("p", {}, "恢复后从当前题目和剩余时间继续。"),
      el("button", { class: "btn btn-primary", onclick: () => transition("resume") }, "恢复作答"));
    return;
  }
  const step = current();
  const ctx = {
    get state() { return state; }, step, items: step.qids.map(qid => state.items[qid]), group: state.groups[step.group_id],
    answers: state.answers, strict: !state.practice, practice: state.practice, timing: state.timing,
    save, event: (type, data) => sendEvent(type, data, step.sid), next: () => nextStep(step.sid),
    mediaEnded: async sid => {
      const result = await sendEvent("media_ended", { sid }, sid);
      if (result && state.current.sid === sid) {
        countdown.sync(state.current.clock, state.timing);
        header();
      }
      return result;
    },
    getPointer: gid => ({ index: pointers[gid] || 0 }),
    savePointer: (gid, index) => {
      pointers[gid] = index; writeSession(pointerKey, pointers); header(); showFeedback();
    }
  };
  view = renderStep(ctx);
  view.onInstantFeedback ||= ctx.onInstantFeedback;
  const pane = (cls, content) => el("div", { class: cls }, content);
  if (view.layout === "split") {
    $("body").append(pane("pane pane-left", view.left), pane("pane pane-right", view.right));
  } else $("body").append(pane("layout-center", view.left));
  header();
  showFeedback();
  view.focus?.();
}

function showPanel(title, body, action) {
  const panel = el("section", { class: "modal", role: "dialog", "aria-modal": "true", "aria-label": title },
    el("h2", {}, title), body, el("div", { class: "actions" }, action, el("button", {class:"btn", onclick:()=>$("leave-btn").click()}, "保存退出")));
  $("overlay-host").append(el("div", { class: "modal-host" }, panel));
  action.focus();
}

function intro() {
  const step = current();
  const scope = moduleSteps();
  const timed = state.timing.mode !== "untimed";
  const limits = [...new Set(scope.map(s => s.clock_id))];
  const spans = limits.map(cid => scope.find(s => s.clock_id === cid).limit).filter(Boolean);
  const note = {
    READING: "同一模块内可以返回检查。使用下方导航逐题阅读，也可以打开答题卡选择题组。",
    LISTENING: "先听材料，再选择答案。同组材料播放结束后才开始作答倒计时。",
    WRITING: "按题目要求排列词块或输入英文作答。输入内容会自动保存。",
    SPEAKING: "先听提示，再使用麦克风作答。请确认浏览器拥有麦克风权限。"
  }[step.section];
  const total = spans.reduce((a, b) => a + b, 0);
  $("timer").textContent = "说明页";
  showPanel(sectionNames[step.section] + (state.practice ? " · 专项练习" : " · Module " + step.module),
    el("div", {}, el("p", {}, state.attempt.title),
      el("div", { class: "intro-stats" },
        el("span", { class: "badge" }, questions(scope).length + " 题"),
        el("span", { class: "badge" }, !timed ? "不限时" : total ? "作答预算 " + fmtDuration(total * 1000) : timingNames[state.timing.mode])),
      el("p", {}, note),
      el("p", { class: "small muted" }, "说明页不计时。进入作答后可调整倒计时或隐藏时间。")),
    el("button", { class: "btn btn-primary btn-lg", onclick: () => transition("start") }, "开始作答"));
}

async function nextStep(sid = current().sid) {
  if (sid !== current().sid || moving || !state.current.entered || $("next-btn").disabled) return;
  if (view?.moveBy?.(1)) return;
  const scope = moduleSteps();
  if (current().pos !== scope.at(-1).pos) return transition("next", {}, sid);
  const end = current().pos === state.steps.length - 1;
  const missed = pending(scope);
  const message = "本模块" + (missed ? "还有 " + missed + " 题未答。" : "已全部作答。")
    + (end ? "交卷后将生成报告。" : "进入下一模块后，当前模块将锁定。");
  if (await confirmDialog(message, { ok: end ? "交卷" : "完成模块" })) {
    await transition("module_submit", { module_key: current().module_key }, sid);
  }
}

$("prev-btn").onclick = () => {
  if (view?.moveBy?.(-1)) return;
  const pos = current().pos - 1;
  if (state.steps[pos]?.can_jump) transition("step_enter", { pos });
};
$("next-btn").onclick = () => nextStep();
$("pause-btn").onclick = () => transition("pause");
$("mark-btn").onclick = async () => {
  try {
    const sid = current().sid;
    if (moving) return;
    const res = await sendEvent("mark", { sid });
    if (res && state.current.sid === sid) header();
    else if (res) display();
  } catch (err) { toast(err.message, "err"); }
};
$("leave-btn").onclick = async () => {
  if (moving) return;
  const clock = state.current.clock;
  const pause = state.timing.pause_allowed && clock.started && !clock.paused;
  const note = pause ? "保存后将暂停练习，可从首页继续。" :
    state.timing.mode === "untimed" || !clock.started ? "可以从首页继续这次作答。" : "保存后可以从首页继续，当前倒计时将继续运行。";
  if (!await confirmDialog(note, {ok:"保存退出"})) return;
  moving = true;
  try {
    if (await view?.beforeLeave?.() === false || !await flush()) return;
    if (pause) await sendEvent("pause", {});
    location.assign("/");
  } catch (err) { toast(err.message, "err"); }
  finally { moving = false; }
};
$("submit-btn").onclick = async () => {
  const sid = current().sid;
  const missing = pending(state.steps);
  const message = (missing ? "整场还有 " + missing + " 题未作答。" : "已完成整场作答。") + "交卷后可查看答案和解析。";
  if (await confirmDialog(message, { ok: "提交整场" })) transition("submit", { reason: "manual" }, sid);
};

$("timing-btn").onclick = () => {
  const mode = el("select", { id: "exam-timing" }, ...Object.entries(timingNames)
    .map(([value, name]) => el("option", { value }, name)));
  mode.value = state.timing.mode;
  const show = el("input", { type: "checkbox", checked: state.timing.show_clock });
  const sid = current().sid;
  const tools = el("div", { class: "row" },
    el("button", { class: "btn btn-sm", onclick: () => {
      const scale = Number(localStorage.getItem("toefl-font-scale") || 1);
      window.__toefl.applyFontScale(scale >= 1.3 ? 1 : scale + 0.1);
    } }, "调整字号"),
    el("button", { class: "btn btn-sm", onclick: () => window.__toefl.applyTheme(
      document.documentElement.dataset.theme === "dark" ? "light" : "dark") }, "切换明暗"),
    document.fullscreenEnabled ? el("button", { class: "btn btn-sm", onclick: () => {
      if (document.fullscreenElement) document.exitFullscreen();
      else document.documentElement.requestFullscreen();
    } }, "切换全屏") : null);
  modal({ title: "作答计时", body: el("div", {},
    el("label", { class: "field" }, "计时方式", mode),
    el("label", { class: "field-inline" }, show, "显示作答时间"),
    el("p", { class: "small muted" }, "严格计时到时自动进入下一阶段。切换到不限时会保留剩余时间，重新开启时从该处继续。"), tools),
    actions: [{ label: "取消" }, { label: "应用", kind: "btn-primary", onClick: () =>
      transition("timing", { mode: mode.value, show_clock: show.checked }, sid) }]
  });
};

$("review-btn").onclick = () => {
  const scope = moduleSteps();
  const list = el("div", { class: "list" });
  for (const [i, step] of scope.entries()) {
    const missing = pending([step]);
    const caption = missing === 0 ? "已答" : missing === step.qids.length ? "未答" : "部分已答";
    list.append(el("button", { disabled: !step.can_jump, onclick: () => {
      host.remove();
      if (step.sid !== current().sid) transition("step_enter", { pos: step.pos });
    } }, el("strong", {}, String(i + 1)), el("span", {}, taskNames[step.task_type]),
    el("span", { class: "badge" }, caption), state.marks.includes(step.sid) ? "已标记" : ""));
  }
  const host = el("div", { class: "drawer-host" }, el("section", { class: "drawer", role: "dialog", "aria-label": "模块答题卡" },
    el("header", {}, el("strong", {}, "模块答题卡"), el("span", { class: "small muted" },
      "未答 " + pending(scope) + " / " + questions(scope).length), el("button", { class: "btn btn-sm", onclick: () => host.remove() }, "关闭")),
    list));
  host.onclick = e => { if (e.target === host) host.remove(); };
  document.body.append(host);
};

document.addEventListener("keydown", e => {
  if (!state || !view || moving || e.repeat || e.ctrlKey || e.metaKey || e.altKey ||
      e.target.closest?.("input,textarea,select,[contenteditable=true]") || document.querySelector(".modal-host,.drawer-host")) return;
  if (e.key === "ArrowRight") { e.preventDefault(); nextStep(); }
  else if (e.key === "ArrowLeft") { e.preventDefault(); $("prev-btn").click(); }
  else if (e.key.toLowerCase() === "m") { e.preventDefault(); $("mark-btn").click(); }
  else if (view.keymap?.[e.key.toLowerCase()]) { e.preventDefault(); view.keymap[e.key.toLowerCase()](); }
});

try {
  if (setState((await get(url)).state)) {
    for (const [qid, draft] of Object.entries(drafts)) {
      if (!current().qids.includes(qid)) delete drafts[qid];
      else {
        sequence = Math.max(sequence, draft.seq);
        state.answers[qid] = { ...state.answers[qid], payload: draft.payload, status: "answered" };
      }
    }
    writeSession(draftKey, drafts);
    display();
    if (Object.keys(drafts).length) flush();
  }
} catch (err) {
  $("body").append(el("div", { class: "card" }, el("p", {}, err.message),
    el("button", { class: "btn", onclick: () => location.reload() }, "重新载入")));
}
