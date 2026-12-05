// 写作类渲染：Build a Sentence / Write an Email / Write for an Academic Discussion
import { el, clear, wordCount, toast } from "../api.js";

export function renderWriting(ctx) {
  if (ctx.step.task_type === "build_sentence") return renderBuildSentence(ctx);
  return renderEssay(ctx);
}

// ------------------------------------------------------------ 组句
function sentenceParts(render) {
  return render.sentence_template || [
    render.prefix || "", ...Array(render.slot_count || 0).fill(null), render.suffix || ""
  ];
}

export function sentenceText(render, words = []) {
  let slot = 0;
  return sentenceParts(render).map(part => part === null ? (words[slot++] || "____") : part)
    .filter(Boolean).join(" ").replace(/\s+([,.;?!:])/g, "$1");
}

function renderBuildSentence(ctx) {
  const item = ctx.items[0];
  const render = item.render || {};
  const tiles = render.tiles || [];
  const template = sentenceParts(render);
  const stored = ctx.answers[item.qid]?.payload?.order || [];
  const slots = Array.from({ length: render.slot_count }, (_, i) =>
    tiles.find(tile => String(tile.i) === String(stored[i]))?.i ?? null);
  let dragged = null;
  let selectedSlot = slots.indexOf(null);

  const left = el("div", {},
    el("div", { class: "q-index" }, "Build a Sentence"),
    el("div", { class: "material-card" },
      el("div", { class: "small muted" }, render.context?.speaker1?.name || "Speaker 1"),
      el("div", { class: "q-text" }, render.prompt || render.context?.speaker1?.text || "")),
    el("p", { class: "small muted" },
      "点击词块依次填入。也可以先选空格、拖动词块换位，或点击已填词块将其移回。"));

  const line = el("div", { class: "sentence-line sentence-slot", "aria-label": "组句作答区" });
  const pool = el("div", { class: "tile-pool", "aria-label": "备选词块" });
  const count = el("span", { class: "small muted" });
  const reset = el("button", { type: "button", class: "btn btn-sm", onclick: () => {
    slots.fill(null);
    changed();
  } }, "重置");
  const right = el("div", { class: "q-block" }, line, el("h4", {}, "词块"), pool,
    el("div", { class: "row", style: "margin-top:12px" }, reset, count));

  function changed() {
    const keepFocus = line.contains(document.activeElement) || pool.contains(document.activeElement)
      || document.activeElement === reset;
    const payload = slots.some(id => id !== null) ? slots.slice() : [];
    ctx.save(item.qid, { order: payload }, { debounce: 200 });
    selectedSlot = slots.indexOf(null);
    paint();
    if (keepFocus) {
      const next = selectedSlot >= 0 ? pool.querySelector("button") : line.querySelector("button");
      next?.focus({ preventScroll: true });
    }
  }

  function put(id, target) {
    if (target < 0 || !tiles.some(tile => tile.i === id)) return;
    const from = slots.indexOf(id);
    if (from === target) return;
    // Occupied slots exchange positions. A replaced tile from the pool returns there.
    if (from >= 0) slots[from] = slots[target];
    slots[target] = id;
    changed();
  }

  function tileButton(tile, index) {
    const placed = index !== null;
    const button = el("button", {
      type: "button", class: placed ? "tile placed" : "tile", draggable: "true",
      dataset: { tile: String(tile.i) },
      "aria-label": placed ? `空格 ${index + 1}，${tile.t}，点击移回词库` : tile.t,
      onclick: () => {
        if (placed) {
          slots[index] = null;
          changed();
        } else {
          put(tile.i, selectedSlot);
        }
      }
    }, tile.t);
    button.addEventListener("dragstart", event => {
      dragged = tile.i;
      event.dataTransfer.setData("text/plain", String(tile.i));
      event.dataTransfer.effectAllowed = "move";
    });
    button.addEventListener("dragend", () => { dragged = null; });
    return button;
  }

  function paint() {
    clear(line);
    let index = 0;
    template.forEach(part => {
      if (part !== null) {
        if (!part) return;
        const fixed = el("span", { class: "fixed-text" }, part);
        const previous = line.lastElementChild;
        if (previous && /^[.,?!:;]+$/.test(part.trim())) {
          const group = el("span", { class: "sentence-punctuated" });
          line.appendChild(group);
          group.append(previous, fixed);
        } else {
          line.appendChild(fixed);
        }
        return;
      }
      const target = index++;
      const tile = tiles.find(t => t.i === slots[target]);
      const node = tile ? tileButton(tile, target) : el("button", {
        type: "button", class: target === selectedSlot ? "tile placed" : "tile",
        "aria-label": `选择空格 ${target + 1}`, "aria-pressed": String(target === selectedSlot),
        onclick: () => {
          selectedSlot = target;
          paint();
          pool.querySelector("button")?.focus();
        }
      }, "____");
      node.dataset.slot = String(target);
      line.appendChild(node);
    });
    clear(pool);
    tiles.filter(tile => !slots.includes(tile.i)).forEach(tile => pool.appendChild(tileButton(tile, null)));
    const filled = slots.filter(id => id !== null).length;
    reset.disabled = filled === 0;
    count.textContent = `已填 ${filled} / ${slots.length}`;
  }

  line.addEventListener("dragover", event => { if (dragged !== null) event.preventDefault(); });
  line.addEventListener("drop", event => {
    event.preventDefault();
    if (dragged === null) return;
    const slot = event.target.closest("[data-slot]");
    put(dragged, slot ? Number(slot.dataset.slot) : selectedSlot);
    dragged = null;
  });
  pool.addEventListener("dragover", event => { if (slots.includes(dragged) && dragged !== null) event.preventDefault(); });
  pool.addEventListener("drop", event => {
    event.preventDefault();
    const from = slots.indexOf(dragged);
    if (dragged !== null && from >= 0) {
      slots[from] = null;
      changed();
    }
    dragged = null;
  });
  ctx.onInstantFeedback = result => {
    const expected = result?.solution?.ordered;
    if (!expected || slots.includes(null)) return;
    const mine = slots.map(id => tiles.find(tile => tile.i === id)?.t || "");
    if (JSON.stringify(mine) !== JSON.stringify(expected)) {
      toast(`参考答案：${sentenceText(render, expected)}`, "err");
    }
  };
  paint();
  return { layout: "split", left, right, responseComplete: () => !slots.includes(null), focus: () => pool.querySelector("button")?.focus(), keymap: {} };
}

// ------------------------------------------------------------ 邮件 / 学术讨论
function renderEssay(ctx) {
  const item = ctx.items[0];
  const task = item.render;
  const isEmail = item.task_type === "email";
  const left = el("section", {},
    el("h2", {}, isEmail ? "Write an Email" : "Write for an Academic Discussion"),
    el("div", { class: "material-card", html: task.prompt_html || "" }));
  const area = el("textarea", {
    class: "write-area", lang: "en", "aria-label": "Your response",
    spellcheck: "false", autocomplete: "off", autocorrect: "off", autocapitalize: "off",
    placeholder: isEmail ? "Write your email here…" : "Write your response here…"
  });
  area.value = ctx.answers[item.qid]?.payload?.text || "";
  const counter = el("span", { class: "word-count" });
  let clipboard = "";
  const saveText = () => {
    const words = wordCount(area.value);
    counter.textContent = words + " words";
    ctx.save(item.qid, { text: area.value, words }, { debounce: 350 });
  };
  counter.textContent = wordCount(area.value) + " words";
  // A toolbar edit is one undo step, even when the browser groups native typing.
  const capture = () => ({text:area.value, start:area.selectionStart, end:area.selectionEnd});
  const undo = [], redo = [];
  let previous = capture();
  function remember() {
    if (previous.text === area.value) return;
    undo.push(previous);
    if (undo.length > 250) undo.shift();
    redo.length = 0;
    previous = capture();
    saveText();
  }
  function restore(from, to) {
    const snapshot = from.pop();
    if (!snapshot) return;
    to.push(capture());
    area.value = snapshot.text;
    area.focus();
    area.setSelectionRange(snapshot.start, snapshot.end);
    previous = capture();
    saveText();
  }
  function replaceSelection(text) {
    previous = capture();
    area.setRangeText(text, area.selectionStart, area.selectionEnd, "end");
    area.focus();
    remember();
  }
  area.addEventListener("beforeinput", event => {
    if (event.inputType === "historyUndo" || event.inputType === "historyRedo") {
      event.preventDefault();
      if (event.inputType === "historyUndo") restore(undo, redo); else restore(redo, undo);
    } else if (!event.isComposing) previous = capture();
  });
  area.addEventListener("keydown", event => {
    if (!event.ctrlKey && !event.metaKey) return;
    const key = event.key.toLowerCase();
    if (key !== "z" && key !== "y") return;
    event.preventDefault();
    if (key === "y" || event.shiftKey) restore(redo, undo); else restore(undo, redo);
  });
  const button = (label, action) => el("button", {type:"button", class:"btn btn-sm", onclick:action}, label);
  const cut = button("Cut", () => {
    const text = area.value.slice(area.selectionStart, area.selectionEnd);
    if (!text) return;
    clipboard = text;
    replaceSelection("");
  });
  const paste = button("Paste", () => {
    if (clipboard) replaceSelection(clipboard);
    else toast("请先在作答区选择文字并剪切或复制。");
  });
  const toggle = button("Hide word count", () => {
    counter.hidden = !counter.hidden;
    toggle.textContent = counter.hidden ? "Show word count" : "Hide word count";
  });
  const tools = el("div", {class:"editor-toolbar"}, cut, paste,
    button("Undo", () => restore(undo,redo)), button("Redo", () => restore(redo,undo)), toggle, counter);
  area.addEventListener("input", remember);
  for (const type of ["cut", "copy"]) {
    area.addEventListener(type, () => { clipboard = area.value.slice(area.selectionStart, area.selectionEnd); });
  }
  area.addEventListener("paste", event => {
    if (ctx.strict && event.clipboardData?.getData("text") !== clipboard) {
      event.preventDefault();
      toast("模考可粘贴在本题作答区复制或剪切的文字。");
    }
  });
  const right = el("section", {class:"editor-wrap"}, el("h3", {}, "Your Response"),
    task.response_header_html ? el("div", {class:"response-header",html:task.response_header_html}) : null,
    tools, area);
  if (ctx.practice) right.append(el("div", {class:"row essay-actions"},
    task.min_words > 0 ? el("span",{class:"small muted"}, "本题练习目标 " + task.min_words + " 词") : null,
    button("导出 TXT", () => exportEssay(item, area.value))));
  return {layout:"split", left, right, focus:()=>area.focus(), keymap:{}};
}

function exportEssay(item, text) {
  const prompt = (item.render?.prompt_html || "").replace(/<[^>]+>/g, " ").replace(/\s+/g, " ").trim();
  const content = `【题目】\n${prompt}\n\n【我的作文】\n${text}\n`;
  const blob = new Blob([content], { type: "text/plain;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `essay-${item.qid}.txt`;
  a.click();
  URL.revokeObjectURL(a.href);
}
