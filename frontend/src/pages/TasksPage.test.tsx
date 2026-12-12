import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/client", () => ({
  getTasks: vi.fn(),
  cancelTask: vi.fn(),
  mediainfoStatus: vi.fn(),
  pauseMediainfo: vi.fn(),
  resumeMediainfo: vi.fn(),
}));

import { cancelTask, getTasks, mediainfoStatus, pauseMediainfo, resumeMediainfo } from "../api/client";
import type { MediainfoScanStatus, Task, TasksResponse } from "../api/types";
import { ApiError } from "../api/types";
import TasksPage from "./TasksPage";

const NOW = 1_800_000_000;

function task(over: Partial<Task>): Task {
  return {
    id: "t", kind: "commit", title: "Titre", state: "running", step: null, percent: null,
    created_at: NOW - 120, started_at: NOW - 60, finished_at: null, error: null, result: null,
    cancellable: true, ...over,
  };
}

const RESPONSE: TasksResponse = {
  active: [task({ id: "a1", kind: "commit", title: "Movie.2020.BluRay-TEAM", step: "staging", percent: 42 })],
  queued: [task({ id: "q1", kind: "integrity", title: "Show.S01.WEB-TEAM", state: "queued", started_at: null })],
  recent: [
    task({ id: "r1", kind: "gapscan", title: "Scan c411", state: "done", finished_at: NOW - 10, cancellable: false }),
    task({
      id: "r2", kind: "upload_preview", title: "Bernie.1996", state: "interrupted",
      finished_at: NOW - 5, error: "Interrompue par un redémarrage de nfogen.", cancellable: false,
    }),
  ],
  pacers: {
    c411: { base_interval: 2, current_interval: 2, paused_until: null, last_rate_limited_at: null, requests_last_minute: 3 },
  },
};

const MI_IDLE: MediainfoScanStatus = {
  state: "idle", pause_reason: null, current: null, queued: 0, done_in_batch: 0, batch_total: 0,
};

beforeEach(() => {
  vi.mocked(getTasks).mockReset();
  vi.mocked(cancelTask).mockReset();
  vi.mocked(mediainfoStatus).mockResolvedValue(MI_IDLE);
  vi.spyOn(Date, "now").mockReturnValue(NOW * 1000);
});

afterEach(() => vi.restoreAllMocks());

describe("TasksPage", () => {
  it("affiche les trois blocs, les libelles francais et la cadence tracker", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    render(<TasksPage />);

    expect(await screen.findByText("Movie.2020.BluRay-TEAM")).toBeInTheDocument();
    const enCours = screen.getByRole("region", { name: "En cours" });
    const enAttente = screen.getByRole("region", { name: "En attente" });
    const recentes = screen.getByRole("region", { name: "Récentes" });

    expect(within(enCours).getByText("Mise en scène")).toBeInTheDocument();
    expect(within(enCours).getByText("en cours")).toBeInTheDocument();
    expect(within(enCours).getByRole("progressbar")).toHaveAttribute("aria-valuenow", "42");
    expect(within(enAttente).getByText("Show.S01.WEB-TEAM")).toBeInTheDocument();
    expect(within(enAttente).getByText("Vérification d'intégrité")).toBeInTheDocument();
    expect(within(enAttente).getByText("en attente")).toBeInTheDocument();
    expect(within(recentes).getByText("Scan GapScan")).toBeInTheDocument();
    expect(within(recentes).getByText("terminée")).toBeInTheDocument();
    expect(within(recentes).getByText("Prévisualisation")).toBeInTheDocument();

    expect(screen.getByText("C411 : 1 requête / 2 s")).toBeInTheDocument();
    // Jamais de libelle brut
    expect(screen.queryByText("queued")).not.toBeInTheDocument();
  });

  it("affiche taille, debit et temps restant pendant la copie", async () => {
    const MB = 1024 * 1024;
    vi.mocked(getTasks).mockResolvedValue({
      ...RESPONSE,
      active: [task({
        id: "a2", title: "Copie.2024-TEAM", step: "staging", percent: 42,
        transfer: { bytes_done: 420 * MB, bytes_total: 1000 * MB, rate_bps: 58 * MB, eta_seconds: 10 },
      })],
    });
    render(<TasksPage />);

    expect(
      await screen.findByText(/Mise en scène — 42% · 420,0 Mo \/ 1000,0 Mo · 58,0 Mo\/s · reste ~10 s/),
    ).toBeInTheDocument();
  });

  it("une tache interrompue affiche « interrompue » et son message", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    render(<TasksPage />);

    const recentes = await screen.findByRole("region", { name: "Récentes" });
    expect(within(recentes).getByText("interrompue")).toBeInTheDocument();
    expect(within(recentes).getByText("Interrompue par un redémarrage de nfogen.")).toBeInTheDocument();
  });

  it("Annuler appelle cancelTask, uniquement pour les taches annulables", async () => {
    vi.mocked(getTasks).mockResolvedValue({
      ...RESPONSE,
      active: [...RESPONSE.active, task({ id: "g1", kind: "gapscan", title: "Scan bloque", cancellable: false })],
    });
    vi.mocked(cancelTask).mockResolvedValue({ cancelled: true });
    const user = userEvent.setup();
    render(<TasksPage />);

    const enCours = await screen.findByRole("region", { name: "En cours" });
    // 1 bouton en cours (gapscan non annulable) + 1 en attente
    expect(within(enCours).getAllByRole("button", { name: /Annuler/ })).toHaveLength(1);
    await user.click(within(enCours).getByRole("button", { name: /Annuler/ }));

    expect(cancelTask).toHaveBeenCalledWith("a1");
    await waitFor(() => expect(getTasks).toHaveBeenCalledTimes(2));
  });

  it("un refus d'annulation (409) s'affiche en bandeau sans casser la page", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    vi.mocked(cancelTask).mockRejectedValue(new ApiError(409, "Cette tâche ne peut pas être annulée ici."));
    const user = userEvent.setup();
    render(<TasksPage />);

    const enAttente = await screen.findByRole("region", { name: "En attente" });
    await user.click(within(enAttente).getByRole("button", { name: /Annuler/ }));

    expect(await screen.findByText("Cette tâche ne peut pas être annulée ici.")).toBeInTheDocument();
    expect(screen.getByText("Movie.2020.BluRay-TEAM")).toBeInTheDocument();
  });

  it("affiche la pause du pacer et masque l'entete sans pacer", async () => {
    vi.mocked(getTasks).mockResolvedValue({
      ...RESPONSE,
      pacers: {
        c411: {
          base_interval: 2, current_interval: 8, paused_until: NOW + 600,
          last_rate_limited_at: NOW - 5, requests_last_minute: 0,
        },
      },
    });
    const { unmount } = render(<TasksPage />);
    expect(await screen.findByText(/en pause jusqu'à \d{2}:\d{2}/)).toBeInTheDocument();
    unmount();

    vi.mocked(getTasks).mockResolvedValue({ ...RESPONSE, pacers: {} });
    render(<TasksPage />);
    expect(await screen.findByText("Movie.2020.BluRay-TEAM")).toBeInTheDocument();
    expect(screen.queryByText(/requête/)).not.toBeInTheDocument();
  });

  it("un echec d'actualisation garde les dernieres donnees", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      vi.mocked(getTasks).mockResolvedValueOnce(RESPONSE).mockRejectedValue(new ApiError(0, "Connexion perdue"));
      render(<TasksPage />);
      expect(await screen.findByText("Movie.2020.BluRay-TEAM")).toBeInTheDocument();

      await vi.advanceTimersByTimeAsync(2100);

      expect(await screen.findByText(/Actualisation impossible/)).toBeInTheDocument();
      expect(screen.getByText("Movie.2020.BluRay-TEAM")).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
  it("une reponse ancienne arrivee en retard n'ecrase pas des donnees plus recentes", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      let resolveFirst: (value: TasksResponse) => void = () => {};
      const first = new Promise<TasksResponse>((resolve) => {
        resolveFirst = resolve;
      });
      const newer: TasksResponse = {
        ...RESPONSE,
        active: [task({ id: "n1", title: "Nouvelle.Tache-TEAM" })],
      };
      vi.mocked(getTasks).mockReturnValueOnce(first).mockResolvedValue(newer);
      render(<TasksPage />);

      await vi.advanceTimersByTimeAsync(2100); // 2e interrogation, resolue tout de suite
      expect(await screen.findByText("Nouvelle.Tache-TEAM")).toBeInTheDocument();

      await act(async () => {
        resolveFirst(RESPONSE); // la 1re reponse (plus ancienne) arrive en dernier
        await first;
      });

      expect(screen.getByText("Nouvelle.Tache-TEAM")).toBeInTheDocument();
      expect(screen.queryByText("Movie.2020.BluRay-TEAM")).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it("pas d'actualisation apres annulation si la page est demontee", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    let resolveCancel: (value: { cancelled: boolean }) => void = () => {};
    vi.mocked(cancelTask).mockReturnValue(
      new Promise((resolve) => {
        resolveCancel = resolve;
      }),
    );
    const user = userEvent.setup();
    const { unmount } = render(<TasksPage />);

    const enCours = await screen.findByRole("region", { name: "En cours" });
    await user.click(within(enCours).getByRole("button", { name: /Annuler/ }));
    const callsBefore = vi.mocked(getTasks).mock.calls.length;
    unmount();
    resolveCancel({ cancelled: true });
    await new Promise((resolve) => setTimeout(resolve, 0));

    expect(vi.mocked(getTasks).mock.calls.length).toBe(callsBefore);
  });

  it("analyse MediaInfo inactive : aucun encart", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    render(<TasksPage />);
    await screen.findByText("Movie.2020.BluRay-TEAM");
    expect(screen.queryByRole("region", { name: "Analyse MediaInfo" })).not.toBeInTheDocument();
  });

  it("analyse MediaInfo en cours : fichier courant, Mettre en pause appelle pauseMediainfo", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    vi.mocked(mediainfoStatus).mockResolvedValue({
      state: "running", pause_reason: null, current: "Film.2024.mkv", queued: 4, done_in_batch: 6, batch_total: 10,
    });
    vi.mocked(pauseMediainfo).mockResolvedValue({ ...MI_IDLE, state: "paused", pause_reason: "manual" });
    const user = userEvent.setup();
    render(<TasksPage />);

    const panel = await screen.findByRole("region", { name: "Analyse MediaInfo" });
    expect(panel).toHaveTextContent("Film.2024.mkv");
    expect(panel).toHaveTextContent("6 / 10");
    await user.click(within(panel).getByRole("button", { name: "Mettre en pause" }));
    expect(pauseMediainfo).toHaveBeenCalled();
    expect(await within(panel).findByRole("button", { name: "Reprendre" })).toBeInTheDocument();
  });

  it("analyse MediaInfo en pause manuelle : bouton Reprendre", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    vi.mocked(mediainfoStatus).mockResolvedValue({ ...MI_IDLE, state: "paused", pause_reason: "manual", queued: 3 });
    vi.mocked(resumeMediainfo).mockResolvedValue({ ...MI_IDLE, state: "running", queued: 3 });
    const user = userEvent.setup();
    render(<TasksPage />);

    const panel = await screen.findByRole("region", { name: "Analyse MediaInfo" });
    expect(panel).toHaveTextContent("En pause");
    await user.click(within(panel).getByRole("button", { name: "Reprendre" }));
    expect(resumeMediainfo).toHaveBeenCalled();
  });

  it("analyse MediaInfo en pause automatique : la raison est affichée", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    vi.mocked(mediainfoStatus).mockResolvedValue({ ...MI_IDLE, state: "paused", pause_reason: "busy", queued: 3 });
    render(<TasksPage />);

    const panel = await screen.findByRole("region", { name: "Analyse MediaInfo" });
    expect(panel).toHaveTextContent("En pause (upload en cours)");
    expect(within(panel).getByRole("button", { name: "Mettre en pause" })).toBeInTheDocument();
  });

  it("analyse MediaInfo indisponible : la page des tâches s'affiche quand même", async () => {
    vi.mocked(getTasks).mockResolvedValue(RESPONSE);
    vi.mocked(mediainfoStatus).mockRejectedValue(new ApiError(501, "GapScan indisponible"));
    render(<TasksPage />);
    expect(await screen.findByText("Movie.2020.BluRay-TEAM")).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Analyse MediaInfo" })).not.toBeInTheDocument();
  });
});
