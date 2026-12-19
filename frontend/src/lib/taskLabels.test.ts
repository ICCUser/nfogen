import { describe, expect, it } from "vitest";
import { KIND_LABELS } from "./taskLabels";

describe("KIND_LABELS", () => {
  it("nomme la tâche de mise en seed", () => {
    expect(KIND_LABELS.stage_seed).toBe("Mise en seed");
  });
});
