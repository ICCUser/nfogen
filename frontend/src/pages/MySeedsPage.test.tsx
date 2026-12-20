import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/client", () => ({
  getStagedTitles: vi.fn(),
  seedStaged: vi.fn(),
  seedAllStaged: vi.fn(),
  recheckStaged: vi.fn(),
  seedStatus: vi.fn(),
  replaceStagedWithC411: vi.fn(),
  removeStaged: vi.fn(),
}));

import {
  getStagedTitles, recheckStaged, removeStaged, replaceStagedWithC411, seedAllStaged, seedStaged, seedStatus,
} from "../api/client";
import MySeedsPage from "./MySeedsPage";
import type { StagedTitle } from "../api/types";

function title(overrides: Partial<StagedTitle>): StagedTitle {
  return {
    release_name: "Film.2020.1080p.BluRay.x265-T", infohash: "abc", error: null, state: "to_seed",
    on_c411: null, reason: null, staged_at: 1700000000, seeded_at: null, auto: false, job_id: null,
    ...overrides,
  };
}

function overview(items: StagedTitle[], qbittorrent_error: string | null = null) {
  return { items, qbittorrent_error, auto_seed: false };
}

beforeEach(() => {
  vi.mocked(getStagedTitles).mockReset();
  vi.mocked(seedStaged).mockReset().mockResolvedValue({ job_id: "j1" });
  vi.mocked(seedAllStaged).mockReset().mockResolvedValue({ job_ids: ["j1"] });
  vi.mocked(recheckStaged).mockReset().mockResolvedValue({ checked: 1 });
  vi.mocked(seedStatus).mockReset().mockResolvedValue([]);
  vi.mocked(replaceStagedWithC411).mockReset().mockResolvedValue({ job_id: "r1" });
  vi.mocked(removeStaged).mockReset().mockResolvedValue(undefined);
});

describe("MySeedsPage — titres non envoyables", () => {
  const duplicate = {
    kind: "on_tracker" as const,
    message: "Déjà sur C411 (même fichier) sous X.C411-GRP : remplace notre torrent par celui de C411.",
    c411_name: "X.C411-GRP",
  };

  it("affiche la raison et masque Seeder", async () => {
    vi.mocked(getStagedTitles).mockResolvedValue(overview([title({ block: duplicate })]));
    render(<MySeedsPage />);
    expect(await screen.findByText(duplicate.message)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Seeder" })).toBeNull();
  });

  it("Remplacer par le torrent C411 après confirmation", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    vi.mocked(getStagedTitles).mockResolvedValue(
      overview([title({ state: "seeding", seeded_at: 1700000000, block: duplicate })]),
    );
    render(<MySeedsPage />);
    await user.click(await screen.findByRole("button", { name: "Remplacer par le torrent C411" }));
    expect(replaceStagedWithC411).toHaveBeenCalledWith("abc");
  });

  it("Retirer refusé à la confirmation n'appelle rien", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(false);
    vi.mocked(getStagedTitles).mockResolvedValue(
      overview([title({ block: { kind: "beaten", message: "Slot C411 — battu : mise en scène bloquée.", c411_name: null } })]),
    );
    render(<MySeedsPage />);
    await user.click(await screen.findByRole("button", { name: "Retirer" }));
    expect(removeStaged).not.toHaveBeenCalled();
  });
});

describe("MySeedsPage", () => {
  it("liste les titres à seeder et lance Seeder", async () => {
    const user = userEvent.setup();
    vi.mocked(getStagedTitles).mockResolvedValue(overview([title({ reason: "Vérification incomplète" })]));
    render(<MySeedsPage />);
    expect(await screen.findByRole("heading", { name: "Mes seeds", level: 1 })).toBeInTheDocument();
    expect(await screen.findByText("Film.2020.1080p.BluRay.x265-T")).toBeInTheDocument();
    expect(screen.getByText("Vérification incomplète")).toBeInTheDocument();
    expect(screen.getByText("En seed avant l'upload : C411 l'exige à la soumission")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Seeder" }));
    expect(seedStaged).toHaveBeenCalledWith("abc");
  });

  it("Tout seeder appelle seedAllStaged", async () => {
    const user = userEvent.setup();
    vi.mocked(getStagedTitles).mockResolvedValue(overview([title({})]));
    render(<MySeedsPage />);
    await user.click(await screen.findByRole("button", { name: "Tout seeder" }));
    expect(seedAllStaged).toHaveBeenCalled();
  });

  it("un titre illisible n'a pas de bouton", async () => {
    vi.mocked(getStagedTitles).mockResolvedValue(
      overview([title({ release_name: "Broken", infohash: null, error: "Torrent illisible (X)" })]),
    );
    render(<MySeedsPage />);
    const row = (await screen.findByText("Broken")).closest("li")!;
    expect(within(row).getByText("Torrent illisible (X)")).toBeInTheDocument();
    expect(within(row).queryByRole("button")).toBeNull();
  });

  it("badge En ligne sur C411", async () => {
    const user = userEvent.setup();
    vi.mocked(getStagedTitles).mockResolvedValue(
      overview([
        title({ state: "seeding", on_c411: true, seeded_at: 1700000000, auto: true }),
        title({ release_name: "Autre", infohash: "def", state: "seeding", on_c411: false, seeded_at: 1700000000 }),
      ]),
    );
    render(<MySeedsPage />);
    expect(await screen.findByText("En ligne sur C411")).toBeInTheDocument();
    expect(screen.getByText("Pas encore en ligne")).toBeInTheDocument();
    expect(screen.getByText(/seedé automatiquement le/)).toBeInTheDocument();
    expect(screen.getByText(/^seedé le/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Revérifier" }));
    expect(recheckStaged).toHaveBeenCalled();
  });

  it("affiche l'erreur qBittorrent", async () => {
    vi.mocked(getStagedTitles).mockResolvedValue(overview([], "qBittorrent injoignable"));
    render(<MySeedsPage />);
    expect(await screen.findByText("qBittorrent injoignable")).toBeInTheDocument();
  });
});
