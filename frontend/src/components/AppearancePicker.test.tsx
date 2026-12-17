import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it } from "vitest";

import AppearancePicker from "./AppearancePicker";

const root = document.documentElement;

beforeEach(() => {
  localStorage.clear();
  delete root.dataset.theme;
  delete root.dataset.mode;
});

describe("AppearancePicker", () => {
  it("propose 5 couleurs et 3 luminosités, vert et système cochés par défaut", () => {
    render(<AppearancePicker />);
    const colors = screen.getByRole("group", { name: "Couleur" });
    expect(colors.querySelectorAll("input[type=radio]")).toHaveLength(5);
    expect(screen.getByRole("radio", { name: "Vert" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Système" })).toBeChecked();
  });

  it("applique la couleur et la luminosité en direct", async () => {
    render(<AppearancePicker />);
    await userEvent.click(screen.getByRole("radio", { name: "Bleu" }));
    expect(root.dataset.theme).toBe("bleu");
    expect(screen.getByRole("radio", { name: "Bleu" })).toBeChecked();
    await userEvent.click(screen.getByRole("radio", { name: "Sombre" }));
    expect(root.dataset.mode).toBe("dark");
    expect(localStorage.getItem("nfogen.theme")).toBe("bleu");
  });
});
