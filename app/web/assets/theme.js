(() => {
  const key = "wallet-color-theme";
  const root = document.documentElement;
  let saved;
  try {
    saved = localStorage.getItem(key);
  } catch {
    // Browser storage can be disabled.
  }
  root.dataset.theme = saved === "light" || saved === "dark"
    ? saved
    : (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light");

  document.addEventListener("DOMContentLoaded", () => {
    const buttons = document.querySelectorAll("[data-theme-choice]");
    function reflectTheme() {
      for (const button of buttons) {
        button.setAttribute("aria-pressed", String(button.dataset.themeChoice === root.dataset.theme));
      }
    }
    for (const button of buttons) {
      button.addEventListener("click", () => {
        root.dataset.theme = button.dataset.themeChoice;
        reflectTheme();
        try {
          localStorage.setItem(key, root.dataset.theme);
        } catch {
          // A theme change still applies to the current page.
        }
      });
    }
    reflectTheme();
  });
})();
