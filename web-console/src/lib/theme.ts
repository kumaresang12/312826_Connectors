export type Theme = "light" | "dark";

/** localStorage key holding the user's explicit theme choice. */
export const THEME_KEY = "plumbr.theme";

/** The app leans premium/dark; dark is the default when nothing is stored. */
export const DEFAULT_THEME: Theme = "dark";

/**
 * Inline, dependency-free script injected into <head> so the correct theme
 * class is on <html> *before* first paint — this avoids a light→dark flash
 * on load and any SSR/CSR hydration mismatch. Kept as a string literal so it
 * is byte-identical on server and client render.
 */
export const THEME_INIT_SCRIPT = `(function(){try{var t=localStorage.getItem('${THEME_KEY}');var d=t!=='light';var e=document.documentElement;if(d)e.classList.add('dark');e.style.colorScheme=d?'dark':'light';}catch(_){document.documentElement.classList.add('dark');}})();`;

export function getStoredTheme(): Theme {
  if (typeof localStorage === "undefined") return DEFAULT_THEME;
  return localStorage.getItem(THEME_KEY) === "light" ? "light" : "dark";
}

export function applyTheme(theme: Theme): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.classList.toggle("dark", theme === "dark");
  root.style.colorScheme = theme;
}
