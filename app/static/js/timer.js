// The server owns deadlines. A monotonic local anchor keeps the display stable between responses.
export class Countdown {
  constructor({ onExpire } = {}) {
    this.onExpire = onExpire;
  }

  attach(el) { this.el = el; return this; }

  sync(clock, timing) {
    this.stop();
    this.clock = clock;
    this.timing = timing;
    this.anchor = performance.now();
    this.expired = false;
    this.timer = setInterval(() => this.render(), 200);
    this.render();
  }

  stop() { clearInterval(this.timer); }

  render() {
    const { clock, timing } = this;
    const delta = clock.paused || !clock.started ? 0 : performance.now() - this.anchor;
    const remaining = clock.remaining_ms === null ? null : clock.remaining_ms - delta;
    this.el.classList.remove("crit", "warn", "overtime");
    if (!timing.show_clock) this.el.textContent = "时间已隐藏";
    else if (!clock.started) this.el.textContent = timing.mode === "untimed" ? "不限时" : "待计时";
    else if (timing.mode === "untimed") this.el.textContent = "用时 " + format((clock.elapsed_ms || 0) + delta);
    else if (remaining !== null) {
      const overtime = remaining < 0 && timing.mode === "relaxed";
      this.el.textContent = (overtime ? "+" : "") + format(overtime ? -remaining : remaining);
      if (overtime) this.el.classList.add("overtime");
      else if (remaining < 30000) this.el.classList.add("crit");
      else if (remaining < 120000) this.el.classList.add("warn");
    }
    if (clock.started && !clock.paused && remaining !== null && remaining <= 0
        && timing.mode === "strict" && !this.expired) {
      this.expired = true;
      this.stop();
      this.onExpire?.();
    }
  }
}

function format(ms) {
  const seconds = Math.max(0, Math.ceil(ms / 1000));
  return Math.floor(seconds / 60) + ":" + String(seconds % 60).padStart(2, "0");
}
