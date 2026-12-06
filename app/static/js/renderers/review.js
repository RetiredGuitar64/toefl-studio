// 复盘/报告：逐题展示原题、我的答案、正确答案、解析、原文、范文、录音、手动评分
import { el, wordCount, fmtDuration, post, toast, retryButton } from "../api.js";
import { sentenceText } from "./writing.js";
import { renderMaterial } from "./reading.js";
import { originLabel } from "../origin.js";
import { addVolumeControl } from "../listening-volume.js";

const TASK_ZH = {
  complete_words: "单词补全", daily_life: "日常阅读", academic_passage: "学术阅读",
  choose_response: "听音选答", conversation: "听力对话", announcement: "校园公告",
  academic_talk: "学术讲座", build_sentence: "组句", email: "邮件写作",
  academic_discussion: "学术讨论", listen_repeat: "听音复述", interview: "虚拟面试"
};

export function renderReviewItem(item) {
  const head = el("header", {},
    el("span", { class: "badge" }, item.label_en || TASK_ZH[item.task_type] || item.task_type),
    el("span", { class: "small muted" }, originLabel(item.origin)),
    el("span", { style: "flex:1" }),
    statusBadge(item));
  const bookmark=el("button",{class:"btn btn-sm","aria-pressed":String(item.bookmarked),onclick:async()=>{
    bookmark.disabled=true;
    try {
      const result=await post("/api/bookmarks",{question_id:item.qid});
      item.bookmarked=result.bookmarked;
      bookmark.textContent=item.bookmarked?"已收藏":"收藏";
      bookmark.setAttribute("aria-pressed",String(item.bookmarked));
    } catch(err){toast(err.message,"err");} finally {bookmark.disabled=false;}
  }},item.bookmarked?"已收藏":"收藏");
  head.append(bookmark, retryButton(item.qid, item.task_type));

  const body = el("div", { class: "body" });
  const questionBox = el("div", {});
  const group = item.group || {};
  if (group.stimulus && group.stimulus.kind && group.stimulus.kind !== "none"
      && group.stimulus.kind !== "audio_scene") {
    questionBox.appendChild(renderMaterial(group.stimulus));
  }
  if (group.intro?.title) {
    questionBox.appendChild(el("div", { class: "small muted", style: "margin-top:8px" }, group.intro.title));
  }
  questionBox.appendChild(renderQuestion(item));
  body.appendChild(el("div", { class: "answer-box" }, el("h4", {}, "原题"), questionBox));

  body.appendChild(myAnswerBox(item));
  body.appendChild(keyBox(item));

  const extra = el("div", { class: "answer-box" },
    el("h4", {}, "解析 / 原文 / 范文"));
  let hasExtra = false;
  const transcript = group?.solution?.transcript || item.solution?.transcript;
  if (transcript) {
    hasExtra = true;
    extra.appendChild(el("div", { class: "small muted" }, "听力原文"));
    extra.appendChild(el("div", { class: "prose", style: "white-space:pre-wrap" }, transcript));
  }
  if (item.answer_key?.explanation) {
    hasExtra = true;
    extra.append(el("p", {}, item.answer_key.explanation));
  }
  if (item.solution?.explanation) {
    hasExtra = true;
    extra.appendChild(el("div", { class: "small muted", style: "margin-top:8px" }, "解析"));
    extra.appendChild(el("div", { html: item.solution.explanation }));
  }
  if (item.solution?.sample_answer) {
    hasExtra = true;
    extra.appendChild(el("div", { class: "small muted", style: "margin-top:8px" }, "参考答案 / 范文"));
    extra.appendChild(el("div", { class: "response-header", html: item.solution.sample_answer }));
  }
  if (!hasExtra) extra.appendChild(el("div", { class: "small muted" }, "题库未提供解析。"));
  body.appendChild(extra);

  const wrap = el("div", { class: "review-item", id: `item-${item.qid}` });
  wrap.appendChild(head);
  wrap.appendChild(body);
  return wrap;
}

function statusBadge(item) {
  if (item.key_missing || (item.objective && !item.keyed)) return el("span", { class: "badge badge-warn" }, "缺答案键 · 未计分");
  if (!item.objective) return el("span", { class: "badge" }, item.answered ? "已保存" : "未作答");
  if (!item.answered) return el("span", { class: "badge badge-warn" }, "未作答");
  if (item.correct === true) return el("span", { class: "badge badge-ok" }, "正确");
  if (item.correct === false) return el("span", { class: "badge badge-danger" }, "错误");
  return el("span", { class: "badge" }, "已作答");
}

function renderQuestion(item) {
  const render = item.render || {};
  if (item.task_type === "complete_words") {
    const box = el("div", { class: "fill-passage" });
    (render.segments || []).forEach((seg) => {
      if (seg.t === "text") box.appendChild(document.createTextNode(seg.v));
      else box.appendChild(el("span", { class: "blank-hint" }, ` [${"_".repeat(seg.len)}] `));
    });
    return box;
  }
  if (item.task_type === "build_sentence") {
    return el("div", { class: "q-block" },
      el("div", { class: "q-text" }, render.prompt || ""),
      el("div", { class: "small muted" }, sentenceText(render)),
      el("div", { class: "tile-pool" }, ...(render.tiles || []).map((t) => el("span", { class: "tile" }, t.t))));
  }
  if (item.task_type === "email" || item.task_type === "academic_discussion") {
    return el("div", {},
      el("div", { class: "card", html: render.prompt_html || "" }),
      render.response_header_html ? el("div", { class: "response-header", html: render.response_header_html }) : null);
  }
  if (item.task_type === "listen_repeat" || item.task_type === "interview") {
    const box = el("div", { class: "q-block" });
    if (item.media?.audio) box.appendChild(el("audio", { src: `/media/${item.media.audio}`, controls: "true", preload:"none", class: "audio-player" }));
    if (item.media?.video) box.appendChild(el("video", { src: `/media/${item.media.video}`, controls: "true", preload:"none", style: "max-width:100%;border-radius:8px" }));
    if (item.media?.audio || item.media?.video) addVolumeControl(box);
    if (item.solution?.transcript) box.appendChild(el("div", { class: "small muted" }, `原文：${item.solution.transcript}`));
    return box;
  }
  const box = el("div", { class: "q-block" });
  const audio = item.media?.audio || item.group?.stimulus?.audio;
  if (audio) {
    box.appendChild(el("audio", { src: "/media/"+encodeURIComponent(audio), controls: true, preload:"none", class: "audio-player" }));
    addVolumeControl(box);
  }
  box.appendChild(el("div", { class: "q-text" }, render.question || ""));
  const correct = labelsOf(item.answer_key);
  const options = el("div", { class: "options" });
  (render.options || []).forEach((opt) => {
    const mine = labelsOf(item.payload).includes(opt.label);
    const isKey = correct.includes(opt.label);
    const cls = isKey ? "correct" : (mine ? "wrong" : "");
    options.appendChild(el("div", { class: `option ${cls}` },
      el("span", { class: "label" }, opt.label),
      el("span", {}, opt.text)));
  });
  box.appendChild(options);
  return box;
}

function myAnswerBox(item) {
  const box = el("div", { class: "answer-box mine" }, el("h4", {}, "我的答案"));
  const payload = item.payload;
  if (!item.answered) { box.appendChild(el("div", { class: "small muted" }, "（未作答）")); return box; }
  if (item.task_type === "complete_words") {
    const blanks = (payload?.blanks || []);
    const key = item.answer_key?.blanks || [];
    const line = el("div", { class: "mono" });
    key.forEach((b, i) => {
      const mine = (blanks[i] || "").trim();
      const ok = mine && b.answers?.some(a=>mine.toLowerCase()===a.toLowerCase());
      line.appendChild(el("span", { class: ok ? "badge badge-ok" : "badge badge-danger", style: "margin-right:6px" },
        `${i + 1}.${mine || "—"}`));
    });
    box.appendChild(line);
    box.appendChild(el("div", { class: "small muted", style: "margin-top:6px" }, `得分 ${item.units_correct}/${item.unit_total}`));
    return box;
  }
  if (item.task_type === "build_sentence") {
    const tiles = item.render?.tiles || [];
    const order = (payload?.order || []).map((id) => (tiles.find((t) => String(t.i) === String(id)) || {}).t || id);
    box.appendChild(el("div", { class: "prose" }, sentenceText(item.render, order)));
    return box;
  }
  if (item.task_type === "email" || item.task_type === "academic_discussion") {
    const text = payload?.text || "";
    box.appendChild(el("div", { class: "prose" }, text || "（空）"));
    box.appendChild(el("div", { class: "small muted", style: "margin-top:6px" }, `${wordCount(text)} 词 · 用时 ${fmtDuration(item.time_ms)}`));
    return box;
  }
  if (item.task_type === "listen_repeat" || item.task_type === "interview") {
    if (payload?.recording_id) box.append(el("audio", {controls:true,preload:"none",class:"audio-player",
      src:"/api/attempts/"+document.body.dataset.attempt+"/recordings/"+item.qid,"aria-label":"我的口语录音"}));
    box.appendChild(el("div", { class: "small muted" },
      item.answered ? `已完成 ${fmtDuration(payload?.duration_ms || item.time_ms)}` : "（未作答）"));
    return box;
  }
  box.appendChild(el("div", {}, labelsOf(payload).join(", ") || "（未作答）"));
  return box;
}

function keyBox(item) {
  if (!item.objective) {
    return el("div", { class: "answer-box" },
      el("h4", {}, "自评要点"),
      el("div", { class: "small muted" }, {
        email:"核对收件人、写信目的和题目要求的每一点，再检查语气和结尾。",
        academic_discussion:"找出你的立场、理由和具体例子，再检查是否回应了讨论。",
        listen_repeat:"对照原音复听自己的录音，留意漏词、词尾和重音。",
        interview:"回听回答，检查是否直接回应问题，并用理由或例子展开。"
      }[item.task_type]));
  }
  const box = el("div", { class: "answer-box key" }, el("h4", {}, "参考答案"));
  if (!item.keyed) {
    box.appendChild(el("div", { class: "small muted" }, "题库未提供该题答案键，可在「答案维护」补录后参与判分。"));
    if (item.task_type !== "complete_words" || !item.solution?.blanks?.length) return box;
  }
  if (item.task_type === "complete_words") {
    const blanks = item.answer_key?.blanks || item.solution?.blanks || [];
    const terms = [];
    const segments = item.render.segments || [];
    segments.forEach((seg, i) => {
      if (seg.t !== "blank") return;
      const prefix = segments[i-1]?.v?.match(/[a-z]+$/i)?.[0] || "";
      terms.push((seg.i+1)+". "+((blanks[seg.i]?.answers || []).map(s=>prefix+s).join(" / ") || "待核对"));
    });
    box.append(el("div", {class:"prose"}, terms.join("   ")));
    return box;
  }
  if (item.task_type === "build_sentence") {
    box.appendChild(el("div", { class: "prose" },
      sentenceText(item.render, item.answer_key?.ordered)));
    return box;
  }
  box.appendChild(el("div", {}, labelsOf(item.answer_key).join(", ")));
  return box;
}

function labelsOf(key) {
  if (!key) return [];
  if (typeof key === "string") return [key.toUpperCase()];
  if (Array.isArray(key)) return key.map((k) => String(k).toUpperCase());
  if (key.label) return [String(key.label).toUpperCase()];
  if (key.labels) return key.labels.map((k) => String(k).toUpperCase());
  if (key.answers) return key.answers.map((k) => String(k).toUpperCase());
  return [];
}
