// 全局：主题、字号、快捷键
const THEME_KEY = "toefl-theme";
const FONT_KEY = "toefl-font-scale";

export function applyTheme(theme) {
  document.documentElement.dataset.theme = theme === "dark" ? "dark" : "light";
  localStorage.setItem(THEME_KEY, document.documentElement.dataset.theme);
}

export function applyFontScale(scale) {
  const value = Math.min(1.35, Math.max(0.85, Number(scale) || 1));
  document.documentElement.style.setProperty("--font-scale", value);
  localStorage.setItem(FONT_KEY, String(value));
  return value;
}

export function initCommon() {
  applyTheme(localStorage.getItem(THEME_KEY) || "light");
  applyFontScale(localStorage.getItem(FONT_KEY) || 1);

  const themeBtn = document.getElementById("theme-toggle");
  themeBtn?.addEventListener("click", () => {
    applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark");
  });
  document.getElementById("font-up")?.addEventListener("click", () => {
    applyFontScale((Number(localStorage.getItem(FONT_KEY)) || 1) + 0.05);
  });
  document.getElementById("font-down")?.addEventListener("click", () => {
    applyFontScale((Number(localStorage.getItem(FONT_KEY)) || 1) - 0.05);
  });
}

initCommon();
window.__toefl = { applyTheme, applyFontScale };
const menu = document.getElementById("nav-toggle");
menu?.addEventListener("click", () => {
  menu.setAttribute("aria-expanded", String(document.body.classList.toggle("nav-open")));
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && document.body.classList.contains("nav-open")) {
    document.body.classList.remove("nav-open");
    menu.setAttribute("aria-expanded", "false");
    menu.focus();
  }
});
