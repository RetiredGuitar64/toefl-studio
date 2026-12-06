import { el } from "./api.js";

const levels = [1, 2, 4, 6, 8];
const preference = "toefl-listening-gain";
const Audio = window.AudioContext || window.webkitAudioContext;
const sources = new WeakMap();
let level = 4;
let context, input, limiter;

function savedLevel(value) {
  const number = Number(value);
  return levels.includes(number) ? number : 4;
}

try { level = savedLevel(localStorage.getItem(preference)); } catch {}

function applyLevel(next) {
  level = next;
  document.querySelectorAll("select[data-listening-gain]").forEach(select => { select.value = String(next); });
  if (input) {
    input.disconnect();
    input.gain.setTargetAtTime(next, context.currentTime, 0.015);
    input.connect(next === 1 ? context.destination : limiter);
  }
}

window.addEventListener("storage", event => {
  if (event.key === preference) applyLevel(savedLevel(event.newValue));
});

async function activate() {
  context ||= new Audio();
  if (context.state !== "running") await context.resume();
}

async function boost(event) {
  const player = event.target;
  if (!(player instanceof HTMLMediaElement) || player.hasAttribute("data-response-cue")) return;
  try {
    await activate();
    if (context.state !== "running" || player.paused || !player.isConnected) return;
    if (!input) {
      limiter = context.createDynamicsCompressor();
      limiter.threshold.value = -4;
      limiter.knee.value = 3;
      limiter.ratio.value = 18;
      limiter.attack.value = 0.002;
      limiter.release.value = 0.12;
      const peaks = context.createWaveShaper();
      peaks.curve = Float32Array.from({length: 4097}, (_, i) => {
        const x = i / 2048 - 1;
        return Math.abs(x) <= 0.9 ? x : Math.sign(x) * (0.9 + 0.09 * Math.tanh((Math.abs(x) - 0.9) / 0.09));
      });
      limiter.connect(peaks).connect(context.destination);
      input = context.createGain();
      input.gain.value = level;
      applyLevel(level);
    }
    let source = sources.get(player);
    if (!source) {
      source = context.createMediaElementSource(player);
      sources.set(player, source);
      player.addEventListener("pause", () => source.disconnect());
      player.addEventListener("ended", () => source.disconnect());
    }
    source.connect(input);
  } catch {
    // Leave the native player in use if Web Audio is unavailable.
  }
}

export function addVolumeControl(host) {
  if (!Audio) return;
  const select = el("select", { dataset: { listeningGain: "" }, onchange: () => {
    const next = savedLevel(select.value);
    applyLevel(next);
    try { localStorage.setItem(preference, String(next)); } catch {}
    activate().catch(() => {});
  } }, ...levels.map(value => el("option", {value}, value + "×")));
  select.value = String(level);
  host.append(el("label", {class: "field-inline"}, "人声放大", select));
  host.addEventListener("playing", boost, true);
  host.addEventListener("click", () => activate().catch(() => {}), {once: true});
}
