// Apparence : couleur du theme et luminosite, choisies dans Reglages et
// appliquees en direct via deux attributs sur <html> (data-theme, data-mode)
// que themes.css lit. Memorisees dans ce navigateur (localStorage, pas
// sensible). Valeurs par defaut = aucun attribut : vert, et la luminosite
// suit le systeme (prefers-color-scheme), comme avant l'ajout des themes.
// index.html repose les memes attributs avant le premier rendu (pas de
// flash) : garder les cles et valeurs ci-dessous synchronisees avec lui.

export const THEMES = [
  { id: "vert", label: "Vert", swatch: "#0f6a5e" },
  { id: "bleu", label: "Bleu", swatch: "#185ba6" },
  { id: "violet", label: "Violet", swatch: "#63479f" },
  { id: "rose", label: "Rose", swatch: "#90365f" },
  { id: "graphite", label: "Graphite", swatch: "#585c61" },
] as const;

export const MODES = [
  { id: "system", label: "Système" },
  { id: "light", label: "Clair" },
  { id: "dark", label: "Sombre" },
] as const;

export type ThemeId = (typeof THEMES)[number]["id"];
export type ModeId = (typeof MODES)[number]["id"];
export interface Appearance {
  theme: ThemeId;
  mode: ModeId;
}

const THEME_KEY = "nfogen.theme";
const MODE_KEY = "nfogen.mode";
const DEFAULT: Appearance = { theme: "vert", mode: "system" };

function isTheme(v: string | null): v is ThemeId {
  return THEMES.some((t) => t.id === v);
}
function isMode(v: string | null): v is ModeId {
  return MODES.some((m) => m.id === v);
}

export function loadAppearance(): Appearance {
  const theme = localStorage.getItem(THEME_KEY);
  const mode = localStorage.getItem(MODE_KEY);
  return {
    theme: isTheme(theme) ? theme : DEFAULT.theme,
    mode: isMode(mode) ? mode : DEFAULT.mode,
  };
}

function setAttributes({ theme, mode }: Appearance): void {
  const root = document.documentElement;
  if (theme === DEFAULT.theme) delete root.dataset.theme;
  else root.dataset.theme = theme;
  if (mode === DEFAULT.mode) delete root.dataset.mode;
  else root.dataset.mode = mode;
}

export function applyAppearance(appearance: Appearance): void {
  localStorage.setItem(THEME_KEY, appearance.theme);
  localStorage.setItem(MODE_KEY, appearance.mode);
  setAttributes(appearance);
}

export function initAppearance(): void {
  setAttributes(loadAppearance());
}
