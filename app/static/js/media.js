// 媒体播放：本地 HTTP（支持 Range），严格模式禁止拖动/倍速/重播
export class Media {
  constructor({ strict = false, allowRate = false } = {}) {
    this.strict = strict;
    this.allowRate = allowRate;
    this.element = null;
    this.wrapper = null;
    this.onEnded = () => {};
    this.onError = () => {};
    this.onTime = () => {};
    this.sources = [];
    this.index = 0;
  }

  mount(container, sources, { control = true, kind = "audio", endCue = null } = {}) {
    this.sources = sources.filter(Boolean);
    this.endCue = endCue;
    this.index = 0;
    this.wrapper = document.createElement("div");
    this.wrapper.className = "media-wrapper";
    container.appendChild(this.wrapper);
    if (!this.sources.length) {
      this.wrapper.appendChild(textBlock("（本题没有可播放的音频，可直接作答）", "small muted"));
      return this;
    }
    this._build(kind, control);
    return this;
  }

  _build(kind, control) {
    this.element?.remove();
    const cue = this.index === this.sources.length;
    const src = cue ? this.endCue : this.sources[this.index];
    const isVideo = !cue && /\.(mp4|webm|mov)(\?|$)/i.test(src);
    const node = document.createElement(isVideo ? "video" : "audio");
    node.src = cue ? src : `/media/${encodeURIComponent(src).replace(/%2F/g, "/")}`;
    if (cue) node.dataset.responseCue = "";
    node.preload = "auto";
    node.className = isVideo ? "scene-video" : "audio-player";
    node.controls = control && !this.strict && !cue;
    node.addEventListener("ended", () => {
      if (this.element === node) this._ended();
    });
    node.addEventListener("error", () => this._error());
    node.addEventListener("timeupdate", () => this.onTime(node.currentTime, node.duration));
    if (this.strict) {
      node.addEventListener("ratechange", () => { node.playbackRate = 1; });
      node.addEventListener("contextmenu", (e) => e.preventDefault());
    }
    this.element = node;
    this.wrapper.appendChild(node);
    this.retryBox = null;
  }

  _ended() {
    if (this.index + 1 < this.sources.length || (this.endCue && this.index + 1 === this.sources.length)) {
      this.index += 1;
      this._build(this.element.tagName.toLowerCase() === "video" ? "video" : "audio", true);
      this.play();
      return;
    }
    this.onEnded();
  }

  _error() {
    if (this.retryBox) return;
    this.retryBox = document.createElement("div");
    this.retryBox.className = "card tight";
    this.retryBox.appendChild(textBlock("音频加载失败，请检查本地资源后重试（计时未开始）。", "small"));
    const btn = document.createElement("button");
    btn.className = "btn btn-sm btn-primary";
    btn.textContent = "重试";
    btn.addEventListener("click", () => {
      this.retryBox.remove();
      this.retryBox = null;
      const kind = this.element?.tagName.toLowerCase() === "video" ? "video" : "audio";
      this._build(kind, true);
      this.play();
    });
    this.wrapper.appendChild(this.retryBox);
    this.onError();
  }

  play() {
    if (!this.element) return Promise.resolve();
    const p = this.element.play();
    return p?.catch(() => this._error());
  }

  pause() { this.element?.pause(); }
  replay() {
    if (!this.element) return;
    if (this.index > 0) {this.index = 0; this._build("audio", !this.strict);}
    this.element.currentTime = 0;
    this.play();
  }
  setRate(rate) { if (this.element && this.allowRate) this.element.playbackRate = rate; }
  destroy() { this.pause(); this.element = null; this.wrapper?.remove(); }
}

function textBlock(text, cls) {
  const div = document.createElement("div");
  div.className = cls || "";
  div.textContent = text;
  return div;
}
