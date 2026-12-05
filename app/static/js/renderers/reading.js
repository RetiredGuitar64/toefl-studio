import {renderFillBlanks} from "./fill_words.js";
// 阅读类渲染：Complete the Words / Read in Daily Life / Read an Academic Passage
import { el, clear, escapeHtml } from "../api.js";

export function renderReading(ctx) {
  const { step, items } = ctx;
  if (step.task_type === "complete_words") return renderFillBlanks(ctx);
  return renderPassageQuestions(ctx);
}

// ------------------------------------------------------- 阅读理解（含日常阅读）
function renderPassageQuestions(ctx) {
  const { step, items, answers, save, state, group } = ctx;
  const stimulus = group?.stimulus || {};
  const left = el("div", {}, renderMaterial(stimulus));
  const right = el("div", { class: "q-block" });

  let index = Math.max(0, Math.min(ctx.getPointer(step.group_id).index, items.length - 1));
  renderQuestion();

  function moveBy(delta) {
    if (index + delta < 0 || index + delta >= items.length) return false;
    index += delta;
    renderQuestion();
    ctx.savePointer(step.group_id, index);
    right.querySelector(".option")?.focus();
    return true;
  }

  function renderQuestion() {
    clear(right);
    const item = items[index];
    const render = item.render || {};
    const stored = answers[item.qid]?.payload || {};
    left.replaceChildren(renderMaterial(stimulus));
    for (const term of extractQuoted(render.question || "")) {
      const walker = document.createTreeWalker(left, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const start = node.data.toLowerCase().indexOf(term.toLowerCase());
        if (start === -1 || node.parentElement.closest("mark")) continue;
        const match = node.splitText(start);
        match.splitText(term.length);
        match.replaceWith(el("mark", {}, match.data));
        break;
      }
    }

    right.append(el("div", { class: "q-index" }, "本文第 " + (index + 1) + " / " + items.length + " 题"),
      el("div", { class: "q-text" }, render.question || ""));

    const options = el("div", { class: "options" });
    (render.options || []).forEach((opt) => {
      const selected = stored.label === opt.label;
      const btn = el("button", {
        class: `option ${selected ? "selected" : ""}`,
        onclick: () => {
          options.querySelectorAll(".option").forEach((n) => n.classList.remove("selected"));
          btn.classList.add("selected");
          save(item.qid, { label: opt.label });
        }
      }, el("span", { class: "label" }, opt.label), el("span", {}, opt.text));
      options.appendChild(btn);
    });
    right.appendChild(options);
    if (item.key_missing) {
      right.appendChild(el("div", { class: "badge badge-warn" }, "本题答案键缺失（不计分，可在答案维护中补录）"));
    }
  }

  return {
    layout: "split",
    get currentQuestionId() { return items[index].qid; },
    get hasPreviousQuestion() { return index > 0; },
    get hasNextQuestion() { return index + 1 < items.length; },
    moveBy,
    left,
    right,
    focus: () => right.querySelector(".option")?.focus(),
    keymap: {
      1: () => pick(0), 2: () => pick(1), 3: () => pick(2), 4: () => pick(3),
      a: () => pick(0), b: () => pick(1), c: () => pick(2), d: () => pick(3)
    }
  };

  function pick(i) {
    const btns = right.querySelectorAll(".option");
    if (btns[i]) btns[i].click();
  }
}

export function renderMaterial(stimulus) {
  const kind = stimulus?.kind;
  if (kind === "passage") {
    return el("div", { class: "passage" },
      stimulus.title ? el("div", { class: "passage-title" }, stimulus.title) : null,
      el("div", { class: "passage", html: stimulus.html || "" }));
  }
  if (kind === "social_post") {
    return el("div", { class: "material-card material-post" },
      stimulus.headline ? el("div", { class: "headline" }, stimulus.headline) : null,
      el("div", { class: "author" },
        [stimulus.author, stimulus.handle, stimulus.timestamp].filter(Boolean).join(" · ") || " "),
      el("div", { class: "body" }, stimulus.body || ""),
      ...(stimulus.comments || []).map((c) =>
        el("div", { class: "small muted", style: "margin-top:10px" }, `${c.author}: ${c.text}`)));
  }
  if (kind === "email") {
    return el("div", { class: "material-card material-mail" },
      el("div", { class: "meta-line" }, `From: ${stimulus.from || ""}`),
      el("div", { class: "meta-line" }, `To: ${stimulus.to || ""}`),
      el("div", { class: "subject" }, stimulus.subject || ""),
      el("div", { class: "body", style: "white-space:pre-wrap" }, stimulus.body || ""),
      stimulus.date ? el("div", { class: "meta-line", style: "margin-top:10px" }, stimulus.date) : null);
  }
  if (kind === "messages") {
    return el("div", { class: "material-chat" }, ...(stimulus.messages || []).map((m, i) =>
      el("div", { class: `chat-bubble ${i % 2 ? "alt" : ""}` },
        el("div", { class: "who" }, `${m.sender || ""} ${m.time ? "· " + m.time : ""}`),
        el("div", {}, m.text || ""))));
  }
  if (kind === "audio_scene") {
    return el("div", { class: "material-card" },
      stimulus.image ? el("img", { src: `/media/${stimulus.image}`, alt: "scene", style: "max-width:100%;border-radius:10px" }) : null);
  }
  return el("div", { class: "material-card" }, "（本题材料为空）");
}

function extractQuoted(text) {
  const out = [];
  const re = /['"“”‘’]([A-Za-z][A-Za-z\-\s]{1,30})['"“”‘’]/g;
  let m;
  while ((m = re.exec(text)) !== null) {
    const term = m[1].trim();
    if (term && term.split(" ").length <= 3) out.push(term);
  }
  return out.slice(0, 3);
}