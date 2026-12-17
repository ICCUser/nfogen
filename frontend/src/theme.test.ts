import { beforeEach, describe, expect, it } from "vitest";

import { THEMES, applyAppearance, initAppearance, loadAppearance } from "./theme";

const root = document.documentElement;

beforeEach(() => {
  localStorage.clear();
  delete root.dataset.theme;
  delete root.dataset.mode;
});

describe("theme", () => {
  it("propose 5 couleurs, le vert en premier (défaut)", () => {
    expect(THEMES.map((t) => t.id)).toEqual(["vert", "bleu", "violet", "rose", "graphite"]);
  });

  it("par défaut : vert, mode système, aucun attribut posé", () => {
    expect(loadAppearance()).toEqual({ theme: "vert", mode: "system" });
    initAppearance();
    expect(root.dataset.theme).toBeUndefined();
    expect(root.dataset.mode).toBeUndefined();
  });

  it("applique en direct et mémorise le choix", () => {
    applyAppearance({ theme: "bleu", mode: "dark" });
    expect(root.dataset.theme).toBe("bleu");
    expect(root.dataset.mode).toBe("dark");
    expect(loadAppearance()).toEqual({ theme: "bleu", mode: "dark" });
  });

  it("revenir au vert / système retire les attributs", () => {
    applyAppearance({ theme: "rose", mode: "light" });
    applyAppearance({ theme: "vert", mode: "system" });
    expect(root.dataset.theme).toBeUndefined();
    expect(root.dataset.mode).toBeUndefined();
  });

  it("ignore une valeur enregistrée inconnue", () => {
    localStorage.setItem("nfogen.theme", "fluo");
    localStorage.setItem("nfogen.mode", "nuit");
    expect(loadAppearance()).toEqual({ theme: "vert", mode: "system" });
  });
});
