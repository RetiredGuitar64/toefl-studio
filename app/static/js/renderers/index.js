// 题型分发
import { renderReading } from "./reading.js";
import { renderListening } from "./listening.js";
import { renderWriting } from "./writing.js";
import { renderSpeaking } from "./speaking.js";

const RENDERERS = {
  complete_words: renderReading,
  daily_life: renderReading,
  academic_passage: renderReading,
  choose_response: renderListening,
  conversation: renderListening,
  announcement: renderListening,
  academic_talk: renderListening,
  build_sentence: renderWriting,
  email: renderWriting,
  academic_discussion: renderWriting,
  listen_repeat: renderSpeaking,
  interview: renderSpeaking
};

export function renderStep(ctx) {
  const fn = RENDERERS[ctx.step.task_type];
  if (!fn) throw new Error(`未支持的题型 ${ctx.step.task_type}`);
  return fn(ctx);
}

export { renderReviewItem } from "./review.js";