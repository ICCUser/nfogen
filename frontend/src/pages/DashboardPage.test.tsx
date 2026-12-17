import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/client", () => ({
  getDashboard: vi.fn(),
  getUploadReady: vi.fn(),
}));

import { getDashboard, getUploadReady } from "../api/client";
import type { DashboardResponse, UploadReadyCounts } from "../api/types";
import DashboardPage from "./DashboardPage";

const NOW = 1_800_000_000;
const GB = 1024 ** 3;

function days(): DashboardResponse["stats"]["sent_per_day"] {
  return Array.from({ length: 14 }, (_, i) => ({ date: `2026-12-${String(i + 1).padStart(2, "0")}`, count: i % 3 }));
}

const RESPONSE: DashboardResponse = {
  version: "2.3.0",
  started_at: NOW - 5 - (3 * 86400 + 4 * 3600),
  generated_at: NOW - 5,
  services: [
    { id: "radarr", label: "Radarr", state: "ok", detail: "OK · 1 240 films", checked_at: NOW },
    { id: "sonarr", label: "Sonarr", state: "error", detail: "Injoignable", checked_at: NOW },
    { id: "qbittorrent", label: "qBittorrent", state: "unconfigured", detail: "Non configuré", checked_at: null },
    { id: "c411", label: "C411", state: "degraded", detail: "En pause jusqu'à 21:53 (limite atteinte)", checked_at: NOW },
    { id: "tmdb", label: "TMDB", state: "ok", detail: "OK", checked_at: NOW },
  ],
  stats: {
    sent_7d: 23, sent_prev_7d: 18, committed_7d: 25,
    commit_success_7d: { done: 23, failed: 1 },
    gapscan_missing: 318, gapscan_saved_at: NOW - 86400,
    seed_queue: 7,
    sent_per_day: days(),
  },
  storage: {
    staging_dir_configured: true, staging_dir_exists: true,
    staging_free: 1.2 * 1024 * GB, staging_total: 4 * 1024 * GB, db_bytes: 48 * 1024 * 1024,
  },
  tasks: { running: 2, queued: 1 },
  recent_errors: [
    {
      id: "e1", kind: "upload_preview", title: "The.Bear.S03.MULTI.1080p.WEB.x264", state: "error",
      finished_at: NOW - 600, error: "C411 a refusé la requête (HTTP 403)",
    },
  ],
};

const ZERO = { conforme: 0, non_conforme: 0, partiel: 0, inconnu: 0 };
const READY: UploadReadyCounts = {
  movie: {
    slot_free: { ...ZERO, conforme: 35, non_conforme: 2 },
    beats_occupant: { ...ZERO, conforme: 45, non_conforme: 1 },
    coexist: { ...ZERO, conforme: 15 },
  },
  series: { slot_free: { ...ZERO, conforme: 96 }, beats_occupant: ZERO, coexist: ZERO },
};

function renderPage() {
  return render(
    <MemoryRouter>
      <DashboardPage />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.mocked(getDashboard).mockReset();
  vi.mocked(getUploadReady).mockReset();
  vi.mocked(getUploadReady).mockResolvedValue(READY);
  vi.spyOn(Date, "now").mockReturnValue(NOW * 1000);
});

afterEach(() => vi.restoreAllMocks());

describe("DashboardPage", () => {
  it("affiche services, chiffres, stockage et erreurs", async () => {
    vi.mocked(getDashboard).mockResolvedValue(RESPONSE);
    renderPage();

    const services = await screen.findByRole("region", { name: "Services" });
    expect(within(services).getByText("OK · 1 240 films")).toBeInTheDocument();
    expect(within(services).getByText("Injoignable")).toBeInTheDocument();
    expect(within(services).getByText(/: en erreur/)).toBeInTheDocument();
    expect(within(services).getByText("En pause jusqu'à 21:53 (limite atteinte)")).toBeInTheDocument();

    expect(screen.getByText(/nfogen 2\.3\.0 · en ligne depuis 3 j 4 h · actualisé il y a 5 s/)).toBeInTheDocument();

    const week = screen.getByRole("region", { name: "7 derniers jours" });
    expect(within(week).getByText("23")).toBeInTheDocument();
    expect(within(week).getByText("+5 vs semaine d'avant")).toBeInTheDocument();
    expect(within(week).getByText("96 %")).toBeInTheDocument();
    expect(within(week).getByText("1 erreur sur 24")).toBeInTheDocument();
    expect(within(week).getByText("1,2 To libres")).toBeInTheDocument();
    expect(within(week).getByText("48,0 Mo")).toBeInTheDocument();
    expect(within(week).getByRole("img", { name: /14 jours : 13 au total/ })).toBeInTheDocument();
    expect(within(week).getByRole("link", { name: "Voir la file" })).toHaveAttribute("href", "/seed-queue");

    const errors = screen.getByRole("region", { name: "Dernières erreurs" });
    expect(within(errors).getByText("Prévisualisation")).toBeInTheDocument();
    expect(within(errors).getByText("C411 a refusé la requête (HTTP 403)")).toBeInTheDocument();
  });

  it("gere l'absence de scan, de staging et d'erreurs", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      ...RESPONSE,
      stats: { ...RESPONSE.stats, gapscan_missing: null, gapscan_saved_at: null, commit_success_7d: { done: 0, failed: 0 } },
      storage: { ...RESPONSE.storage, staging_dir_configured: false, staging_free: null, staging_total: null },
      recent_errors: [],
    });
    renderPage();

    expect(await screen.findByText("aucun scan enregistré")).toBeInTheDocument();
    expect(screen.getByText("aucune cette semaine")).toBeInTheDocument();
    expect(screen.getByText("Aucune erreur récente.")).toBeInTheDocument();
    expect(screen.getAllByText("Non configuré").length).toBeGreaterThanOrEqual(2);
  });

  it("affiche le dernier message webhook par source", async () => {
    vi.mocked(getDashboard).mockResolvedValue({
      ...RESPONSE,
      webhooks: { radarr: { at: NOW - 120, event: "Download" }, sonarr: null },
    });
    renderPage();

    const card = await screen.findByRole("region", { name: "Webhooks" });
    expect(within(card).getByText("Radarr")).toBeInTheDocument();
    expect(within(card).getByText(/Import · il y a 2 min/)).toBeInTheDocument();
    expect(within(card).getByText("Sonarr")).toBeInTheDocument();
    expect(within(card).getByText("Jamais reçu")).toBeInTheDocument();
  });

  it("masque les webhooks si le serveur ne les renvoie pas", async () => {
    vi.mocked(getDashboard).mockResolvedValue(RESPONSE);
    renderPage();

    await screen.findByRole("region", { name: "Services" });
    expect(screen.queryByRole("region", { name: "Webhooks" })).not.toBeInTheDocument();
  });

  it("affiche une erreur de chargement", async () => {
    vi.mocked(getDashboard).mockRejectedValue(new Error("Token refusé"));
    renderPage();
    expect(await screen.findByRole("alert")).toHaveTextContent("Token refusé");
  });

  it("compte les titres prets pour C411 et ouvre la Bibliotheque filtree", async () => {
    vi.mocked(getDashboard).mockResolvedValue(RESPONSE);
    renderPage();

    const ready = await screen.findByRole("region", { name: "Prêts pour C411" });
    expect(within(ready).getByText("95 prêts")).toBeInTheDocument();
    expect(within(ready).getByText("96 prêts")).toBeInTheDocument();
    expect(within(ready).getByRole("link", { name: "35 films slot libre, conformes" })).toHaveAttribute(
      "href", "/library?media_type=movie&status=slot_free&conformity=conforme",
    );
    expect(within(ready).getByRole("link", { name: "1 film bat l'occupant, non conforme" })).toHaveAttribute(
      "href", "/library?media_type=movie&status=beats_occupant&conformity=non_conforme",
    );
    expect(within(ready).getByRole("link", { name: "95 films prêts" })).toHaveAttribute(
      "href", "/library?media_type=movie&status=upload_ready&conformity=conforme",
    );
  });

  it("n'affiche pas la section si le compte est indisponible", async () => {
    vi.mocked(getDashboard).mockResolvedValue(RESPONSE);
    vi.mocked(getUploadReady).mockRejectedValue(new Error("503"));
    renderPage();
    await screen.findByRole("region", { name: "Services" });
    expect(screen.queryByRole("region", { name: "Prêts pour C411" })).not.toBeInTheDocument();
  });
});
