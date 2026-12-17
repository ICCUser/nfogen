import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/settings", () => ({ logout: vi.fn() }));
vi.mock("../api/client", () => ({
  getTasks: vi.fn(),
}));

import { getTasks } from "../api/client";
import type { Task } from "../api/types";
import userEvent from "@testing-library/user-event";
import { logout } from "../api/settings";
import Sidebar from "./Sidebar";

function task(id: string, state: Task["state"]): Task {
  return {
    id, kind: "commit", title: id, state, step: null, percent: null, created_at: 0,
    started_at: null, finished_at: null, error: null, result: null, cancellable: true,
  };
}

beforeEach(() => {
  vi.mocked(getTasks).mockReset();
  vi.mocked(getTasks).mockResolvedValue({ active: [], queued: [], recent: [], pacers: {} });
});

describe("Sidebar", () => {
  it("affiche un lien vers chacune des 6 pages", () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <Sidebar />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: /Générer/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Bibliothèque/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /À mettre en seed/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Tâches/i })).toHaveAttribute("href", "/taches");
    expect(screen.getByRole("link", { name: /Profils/i })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Réglages/i })).toBeInTheDocument();
  });

  it("affiche la marque NFOGen.nfo avec le logo décoratif", () => {
    const { container } = render(
      <MemoryRouter initialEntries={["/library"]}>
        <Sidebar />
      </MemoryRouter>,
    );
    const logo = container.querySelector('img[src="/favicon.svg"]');
    expect(logo).not.toBeNull();
    expect(logo).toHaveAttribute("alt", "");
    expect(logo?.parentElement?.textContent).toBe("NFOGen.nfo");
  });

  it("marque le lien de la page active avec aria-current", () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <Sidebar />
      </MemoryRouter>,
    );
    expect(screen.getByRole("link", { name: /Bibliothèque/i })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: /Générer/i })).not.toHaveAttribute("aria-current");
  });

  it("affiche la pastille active + en attente a cote de « Tâches »", async () => {
    vi.mocked(getTasks).mockResolvedValue({
      active: [task("a", "running"), task("b", "running")], queued: [task("c", "queued")], recent: [], pacers: {},
    });
    render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    );
    expect(await screen.findByTestId("tasks-count")).toHaveTextContent("3");
  });

  it("n'affiche aucune pastille quand rien n'est en cours", async () => {
    render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    );
    await waitFor(() => expect(getTasks).toHaveBeenCalled());
    expect(screen.queryByTestId("tasks-count")).not.toBeInTheDocument();
  });

  it("un echec d'interrogation ne casse pas la barre laterale", async () => {
    vi.mocked(getTasks).mockRejectedValue(new Error("boom"));
    render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    );
    await waitFor(() => expect(getTasks).toHaveBeenCalled());
    expect(screen.getByRole("link", { name: /Tâches/i })).toBeInTheDocument();
    expect(screen.queryByTestId("tasks-count")).not.toBeInTheDocument();
  });
});

describe("Sidebar — déconnexion", () => {
  it("n'affiche pas « Se déconnecter » sans session à fermer", () => {
    render(
      <MemoryRouter>
        <Sidebar />
      </MemoryRouter>,
    );
    expect(screen.queryByRole("button", { name: "Se déconnecter" })).not.toBeInTheDocument();
  });

  it("« Se déconnecter » appelle logout puis prévient l'appelant", async () => {
    vi.mocked(logout).mockResolvedValue();
    const onLoggedOut = vi.fn();
    render(
      <MemoryRouter>
        <Sidebar canLogout onLoggedOut={onLoggedOut} />
      </MemoryRouter>,
    );
    await userEvent.click(screen.getByRole("button", { name: "Se déconnecter" }));
    await waitFor(() => expect(logout).toHaveBeenCalled());
    await waitFor(() => expect(onLoggedOut).toHaveBeenCalled());
  });
});
