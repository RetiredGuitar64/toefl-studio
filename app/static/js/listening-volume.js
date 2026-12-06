// Share the output stage across questions. Leave native audio connected until
// Web Audio is running, including when the browser requires a user gesture.
let context;
let output;
const sources = new WeakMap();

export async function boostListeningVolume(event) {
  const player = event.target;
  const Audio = window.AudioContext || window.webkitAudioContext;
  if (!Audio || !(player instanceof HTMLMediaElement)) return;
  try {
    context ||= new Audio();
    if (context.state !== "running") await context.resume();
    if (context.state !== "running" || player.paused || !player.isConnected) return;

    if (!output) {
      // +4 dB for quieter speech. Soften high peaks smoothly below full scale.
      const gain = 10 ** (4 / 20);
      const curve = Float32Array.from({length: 4097}, (_, i) => {
        const sample = (i / 2048 - 1) * gain;
        const level = Math.abs(sample);
        if (level <= 0.65) return sample;
        return Math.sign(sample) * (0.65 + 0.32 * Math.tanh((level - 0.65) / 0.32));
      });
      output = context.createWaveShaper();
      output.curve = curve;
      output.connect(context.destination);
    }
    let source = sources.get(player);
    if (!source) {
      source = context.createMediaElementSource(player);
      sources.set(player, source);
      player.addEventListener("pause", () => source.disconnect());
      player.addEventListener("ended", () => source.disconnect());
    }
    source.connect(output);
  } catch {
    // Browsers without an available audio graph keep their native player.
  }
}
