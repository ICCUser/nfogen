import { useState } from "react";

import { type Appearance, MODES, THEMES, applyAppearance, loadAppearance } from "../theme";

/** Choix de la couleur et de la luminosite, appliques en direct (pas de
 * bouton Enregistrer). Vrais boutons radio natifs, visuellement remplaces :
 * fleches du clavier et lecteurs d'ecran fonctionnent sans code en plus. */
export default function AppearancePicker() {
  const [appearance, setAppearance] = useState<Appearance>(loadAppearance);

  function update(next: Appearance) {
    applyAppearance(next);
    setAppearance(next);
  }

  return (
    <div className="space-y-4">
      <fieldset>
        <legend className="text-sm font-medium text-ink-dim">Couleur</legend>
        <div className="mt-2 flex flex-wrap gap-2">
          {THEMES.map((t) => (
            <label
              key={t.id}
              className="flex cursor-pointer items-center gap-2 rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink has-checked:border-accent has-checked:ring-1 has-checked:ring-accent has-focus-visible:outline-2 has-focus-visible:outline-offset-2 has-focus-visible:outline-accent"
            >
              <input
                type="radio"
                name="appearance-theme"
                className="sr-only"
                checked={appearance.theme === t.id}
                onChange={() => update({ ...appearance, theme: t.id })}
              />
              <span aria-hidden="true" className="size-4 rounded-full" style={{ background: t.swatch }} />
              {t.label}
            </label>
          ))}
        </div>
      </fieldset>

      <fieldset>
        <legend className="text-sm font-medium text-ink-dim">Luminosité</legend>
        <div className="mt-2 inline-flex rounded-md border border-line-strong bg-surface p-0.5">
          {MODES.map((m) => (
            <label
              key={m.id}
              className="cursor-pointer rounded px-3 py-1.5 text-sm text-ink-dim has-checked:bg-accent has-checked:text-surface has-focus-visible:outline-2 has-focus-visible:outline-accent"
            >
              <input
                type="radio"
                name="appearance-mode"
                className="sr-only"
                checked={appearance.mode === m.id}
                onChange={() => update({ ...appearance, mode: m.id })}
              />
              {m.label}
            </label>
          ))}
        </div>
      </fieldset>
    </div>
  );
}
