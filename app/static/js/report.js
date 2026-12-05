// 成绩报告 + 逐题复盘
import { get, el, clear, fmtDuration, fmtDate, pct, toast } from "./api.js";
import { renderReviewItem } from "./renderers/review.js";

const attemptId = document.body.dataset.attempt;
const report = (await get(`/api/attempts/${attemptId}/report`)).report;

renderSummary();
renderBreakdown();
renderReview();

function renderSummary() {
  const s = report.summary;
  const host = document.getElementById("summary");
  const accuracy = s.accuracy;
  const ring = el("div", { class: "score-ring", style: `--p:${Math.round((accuracy || 0) * 100)}%` },
    el("div", { class: "inner" },
      el("div", { class: "big" }, pct(accuracy, 0)),
      el("div", { class: "small muted" }, "客观题得分率")));

  host.appendChild(el("div", { class: "score-hero" },
    ring,
    el("div", { class: "grid grid-4", style: "flex:1" },
      statCell("客观题得分", `${s.correct}/${s.keyed_units}`),
      statCell("已答题目", `${s.answered}/${s.question_count}`, `未答 ${s.flat_unanswered} 题`),
      statCell("作答用时", fmtDuration(s.elapsed_ms)),
      statCell("待自评", s.subjective_units+" 题", "口语及开放写作")))); 

  host.appendChild(el("p", { class: "small muted", style: "margin-top:12px" },
    `${report.attempt.title} · ${report.attempt.mode} · 交卷于 ${fmtDate(report.attempt.submitted_at)}`));
  host.append(el("p",{class:"small muted"},"得分率以本次全部可判分的客观题为分母，含未作答题。口语与开放写作单独自评。"));
  if (s.unkeyed) {
    host.appendChild(el("p", { class: "badge badge-warn" },
      `有 ${fmtUnits(s.unkeyed)} 个客观题单位因缺少答案键未计分`));
  }

}

function statCell(label, value, sub) {
  return el("div", { class: "stat" },
    el("span", { class: "value" }, String(value)),
    el("span", { class: "label" }, label),
    sub ? el("span", { class: "small muted" }, sub) : null);
}

function fmtUnits(value) {
  return Number.isInteger(value) ? String(value) : Number(value).toFixed(1);
}

function renderBreakdown() {
  const host = document.getElementById("breakdown");
  const bySection = el("div", { class: "card" }, el("h3", {}, "分项成绩"));
  report.by_section.forEach((sec) => {
    const acc = sec.accuracy;
    bySection.appendChild(el("div", { class: "bar-row", style: "margin-bottom:10px" },
      el("span", {}, sec.label || sec.section),
      el("div", { class: "bar" }, el("i", { style: `width:${Math.round((acc || 0) * 100)}%` })),
      el("span", { class: "num" }, acc === null ? "—" : pct(acc, 0))));
  });
  host.appendChild(bySection);

  const table = el("table", { class: "data" },
    el("thead", {}, el("tr", {},
      el("th", {}, "题型"), el("th", { class: "num" }, "题数"),
      el("th", { class: "num" }, "评分单位"), el("th", { class: "num" }, "得分率"),
      el("th", { class: "num" }, "平均用时"))),
    el("tbody", {}, ...report.by_task.map((t) => el("tr", {},
      el("td", {}, `${t.label_en}${t.label_zh ? ` · ${t.label_zh}` : ""}`),
      el("td", { class: "num" }, t.questions),
      el("td", { class: "num" }, t.keyed_units ? `${t.correct_units}/${t.keyed_units}` : "—"),
      el("td", { class: "num" }, t.accuracy === null ? "—" : pct(t.accuracy, 0)),
      el("td", { class: "num" }, t.avg_time_ms ? fmtDuration(t.avg_time_ms) : "—")))));
  host.appendChild(el("div", { class: "card", style: "grid-column:1/-1" },
    el("h3", {}, "题型明细"), table));
}

function renderReview() {
  const host = document.getElementById("review");
  const filters = el("div", { class: "chip-row" });
  const list = el("div", { class: "grid", style: "gap:12px; margin-top:12px" });
  let current = "all";

  const specs = [
    ["all", "全部"],
    ["wrong", "答错"],
    ["marked","已标记"],
    ["unanswered", "未作答"],
    ["unkeyed", "缺答案键"],
    ["writing", "写作口语"]
  ];
  specs.forEach(([key, label]) => {
    filters.appendChild(el("button", {
      class: `chip ${key === current ? "active" : ""}`,
      onclick: () => { current = key; draw(); }
    }, label));
  });

  function matches(item) {
    if (current === "wrong") return item.answered && item.correct === false;
    if (current === "marked") return item.marked;
    if (current === "unanswered") return !item.answered;
    if (current === "unkeyed") return item.objective && !item.keyed;
    if (current === "writing") return !item.objective;
    return true;
  }

  function draw() {
    filters.querySelectorAll(".chip").forEach((c, i) => {
      c.classList.toggle("active", specs[i][0] === current);
    });
    clear(list);
    const items = report.items.filter(matches);
    if (!items.length) list.appendChild(el("div", { class: "empty" }, "没有符合条件的题目"));
    items.forEach((item) => list.appendChild(renderReviewItem(item)));
  }

  host.appendChild(el("div", { class: "card" },
    el("h3", {}, "逐题复盘"),
    filters,
    list,
    el("div", { class: "row", style: "margin-top:12px" },
      el("button", { class: "btn btn-sm", onclick: () => window.print() }, "打印 / 存 PDF"),
      el("button", {
        class: "btn btn-sm", onclick: () => {
          navigator.clipboard?.writeText(JSON.stringify(
            { attempt: report.attempt, summary: report.summary, by_task: report.by_task }, null, 2));
          toast("已复制成绩摘要");
        }
      }, "复制成绩摘要"),
      el("a", { class: "btn btn-sm", href: "/library" }, "重新模考"),
      el("a", { class: "btn btn-sm", href: "/history" }, "历史记录"))));

  draw();
}