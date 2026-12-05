export function paperLabel(origin) {
  return `${origin.source_label} · ${origin.exam_title}`;
}

export function originLabel(origin) {
  if (!origin) return "题源暂缺";
  const number = origin.first === origin.last ? origin.first : `${origin.first}–${origin.last}`;
  return `${paperLabel(origin)} · ${origin.section} M${origin.module} · 第 ${number} 题`;
}
