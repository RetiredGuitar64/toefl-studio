// Play the shared stimulus once in a mock. Persist completion before starting the response clock.
import { el, clear, toast } from "../api.js";
import { Media } from "../media.js";
import { boostListeningVolume } from "../listening-volume.js";

export function renderListening(ctx) {
  const { step, items, group, practice, state } = ctx;
  const item = items[0];
  const stimulus = group?.stimulus || {};
  const intro = group?.intro || {};
  const quick = step.task_type === "choose_response";
  const played = Boolean(state.media_played[step.media_key || step.group_id]);
  const wrap = el("div", { class: "center-card" });
  wrap.addEventListener("playing", boostListeningVolume, true);
  const mediaHost = el("div", { class: "media-stage" });
  const caption = el("p", { class: "small muted", role: "status" });
  const image = item.media?.image || stimulus.image || intro.image;
  const scene = el("div", { class: "scene-card" },
    el("div", { class: "title" }, quick ? "Listen and choose the best response." : "Listen to the recording."),
    image ? el("img", { src: "/media/" + encodeURIComponent(image), alt: "" }) : null,
    mediaHost, caption);
  const question = el("div", { class: "card", hidden: true });
  wrap.append(scene, question);
  const sources = [...new Set([!quick && intro.audio, intro.narration, stimulus.audio, stimulus.video,
    item.media?.audio, item.media?.video].filter(Boolean))];
  let media;
  let disposed = false;
  let playTimer;

  function showQuestion() {
    clear(question);
    question.hidden = false;
    const prompt = item.render.question || "";
    const hidePrompt = quick && !practice && sources.length && /^Audio:/i.test(prompt);
    question.append(el("div", { class: "q-index" }, "Question " + ((step.question_index || 0) + 1)),
      el("div", { class: "q-text" }, hidePrompt ? "Choose the best response." : prompt.replace(/^Audio:\s*/i, "")));
    const options = el("div", { class: "options" });
    for (const opt of item.render.options || []) {
      const button = el("button", {
        class: "option" + (ctx.answers[item.qid]?.payload.label === opt.label ? " selected" : ""),
        onclick: () => {
          options.querySelectorAll(".option").forEach(node => node.classList.remove("selected"));
          button.classList.add("selected");
          ctx.save(item.qid, { label: opt.label }, { debounce: 0 });
        }
      }, el("span", { class: "label" }, opt.label), el("span", {}, opt.text));
      options.append(button);
    }
    question.append(options);
  }

  async function ready() {
    if (disposed) return;
    try {
      await ctx.mediaEnded(step.sid);
      if (disposed) return;
      caption.textContent = sources.length ? "播放结束，可以作答。" : "此题未附音频，已显示可用题面。";
      showQuestion();
    } catch (error) {
      caption.textContent = "作答计时未能启动。";
      caption.append(el("button", { class: "btn btn-sm", onclick: ready }, "重新连接"));
      toast(error.message, "err");
    }
  }

  const wholeRecording = stimulus.audio_scope === "full_recording" && sources.length > 0;
  if (wholeRecording) {
    const file = stimulus.audio || stimulus.video || sources[0];
    const player = el(/\.mp4$/i.test(file) ? "video" : "audio", {
      controls: true, preload: "metadata", src: "/media/" + file, class: "audio-player"
    });
    const positionKey = "toefl-audio:" + state.attempt.id + ":" + file;
    const remember = () => {
      if (player.readyState && Number.isFinite(player.currentTime)) {
        try { sessionStorage.setItem(positionKey, String(player.currentTime)); } catch {}
      }
    };
    player.addEventListener("loadedmetadata", () => {
      let last = 0;
      try { last = Number(sessionStorage.getItem(positionKey)); } catch {}
      if (last > 0 && last < player.duration) player.currentTime = last;
    });
    player.addEventListener("timeupdate", remember);
    mediaHost.append(player);
    media = {destroy: () => { remember(); player.pause(); }};
    caption.textContent = "整卷录音 · 可拖动定位，换题后保留播放位置。";
    if (!played) {
      const begin = el("button", {class:"btn btn-sm", onclick:async () => {
        player.pause();
        await ready();
        if (!disposed && !question.hidden) begin.remove();
      }}, "已听到本题，开始作答");
      scene.append(begin);
    }
  } else if (sources.length && (!played || practice)) {
    media = new Media({ strict: !practice, allowRate: practice });
    media.mount(mediaHost, sources, { control: practice, kind: item.media?.video || stimulus.video ? "video" : "audio" });
    media.onEnded = ready;
    media.onError = () => { caption.textContent = "录音尚未播完，可重新播放。"; };
    const play = el("button", { class: "btn btn-sm", onclick: () => {
      if (practice && played) media.replay();
      else media.play()?.catch?.(() => {});
    } }, "播放录音");
    scene.append(play);
    media.onTime = () => { if (!practice) play.hidden = true; };
    if (practice) {
      const rate = el("select", { "aria-label": "播放速度", onchange: e => media.setRate(Number(e.target.value)) },
        ...[0.75, 1, 1.25].map(speed => el("option", { value: speed }, speed + "×")));
      rate.value = "1";
      scene.append(rate);
    }
    if (!played) playTimer = setTimeout(() => media.play()?.catch?.(() => {}), 100);
    caption.textContent = played ? "可以重播材料。" : "播放材料期间不消耗作答时间。";
  }
  if (played || practice) showQuestion();
  if (!played && !sources.length) playTimer = setTimeout(ready, 0);
  if (played && !practice && !wholeRecording) caption.textContent = "已听完本组材料。";
  function pick(i) { question.querySelectorAll(".option")[i]?.click(); }
  return {
    layout: "center", left: wrap,
    keymap: { 1: () => pick(0), 2: () => pick(1), 3: () => pick(2), 4: () => pick(3) },
    cleanup: () => { disposed = true; clearTimeout(playTimer); media?.destroy(); }
  };
}
