import { act, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("./api/client", () => ({
  listAllProfiles: vi.fn(),
  readManagedProfile: vi.fn(),
  gapscanConfig: vi.fn(),
  gapscanStatus: vi.fn(),
  libraryResults: vi.fn(),
  getTasks: vi.fn(),
  getStagedTitles: vi.fn(),
  seedStatus: vi.fn(),
  UNAUTHORIZED_EVENT: "nfogen:unauthorized",
  createAccount: vi.fn(),
}));

vi.mock("./api/settings", () => ({
  getAuthStatus: vi.fn(),
  getBaseUrl: vi.fn(() => "/api"),
  setBaseUrl: vi.fn(),
  loginPassword: vi.fn(),
  loginTotp: vi.fn(),
  totpSetup: vi.fn(),
  totpConfirm: vi.fn(),
  logout: vi.fn(),
}));

import { getAuthStatus, logout } from "./api/settings";
import {
  gapscanConfig, gapscanStatus, getStagedTitles, getTasks, libraryResults, listAllProfiles, readManagedProfile, seedStatus,
} from "./api/client";
import App from "./App";

beforeEach(() => {
  vi.mocked(getAuthStatus).mockResolvedValue({
    authRequired: false, authenticated: false, username: null,
    accountsLoginEnabled: true, accountsBootstrapAvailable: false, accountsExist: true,
  });
  vi.mocked(listAllProfiles).mockResolvedValue({ c411: ["video"] });
  vi.mocked(readManagedProfile).mockResolvedValue({
    name: "c411", rules: { tracker: { display_name: "C411" } }, templates: {},
  });
  vi.mocked(gapscanConfig).mockResolvedValue({
    profile: "c411", tracker_configured: true, tracker_base_url: "https://c411.org",
    sonarr_configured: true, sonarr_url: "http://sonarr.local",
    radarr_configured: false, radarr_url: null,
    sonarr_path_mappings: {}, radarr_path_mappings: {},
    tracker_announce_url_configured: false, staging_dir: null,
    qbittorrent_configured: false, qbittorrent_url: null, qbittorrent_verify_ssl: true,
    tmdb_configured: false,
  });
  vi.mocked(gapscanStatus).mockResolvedValue({
    state: "idle", total: 0, processed: 0, started_at: null, finished_at: null, error: null, log: [],
  });
  vi.mocked(libraryResults).mockResolvedValue({ items: [], total: 0, season_packs: [] });
  vi.mocked(getTasks).mockResolvedValue({ active: [], queued: [], recent: [], pacers: {} });
  vi.mocked(getStagedTitles).mockResolvedValue({ items: [], qbittorrent_error: null, auto_seed: false });
  vi.mocked(seedStatus).mockResolvedValue([]);
});

describe("App", () => {
  it("renders one profile selector in the header, not per-page", async () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("combobox", { name: /profil actif/i })).toBeInTheDocument();
  });

  it("affiche un lien de navigation vers la bibliotheque (AUTOMATION.md, sous-projet 8)", async () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: /Bibliothèque/i })).toBeInTheDocument();
  });

  it("n'a plus de lien de navigation 'Scan {tracker}' distinct (fusionne dans Bibliotheque)", async () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    await screen.findByRole("link", { name: /Bibliothèque/i });
    expect(screen.queryByRole("link", { name: /^Scan /i })).not.toBeInTheDocument();
  });

  it("affiche un lien de navigation vers Mes seeds", async () => {
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: /Mes seeds/i })).toBeInTheDocument();
  });

  it("/seed-queue redirige vers /seeds", async () => {
    render(
      <MemoryRouter initialEntries={["/seed-queue"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Mes seeds", level: 1 })).toBeInTheDocument();
  });

  it("sert la page Tâches sur /taches", async () => {
    render(
      <MemoryRouter initialEntries={["/taches"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("heading", { name: "Tâches", level: 1 })).toBeInTheDocument();
  });

  it("non connecté : seul l'écran de connexion s'affiche", async () => {
    vi.mocked(getAuthStatus).mockResolvedValue({
      authRequired: true, authenticated: false, username: null,
      accountsLoginEnabled: true, accountsBootstrapAvailable: false, accountsExist: true,
    });
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("button", { name: "Continuer" })).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(screen.queryByRole("combobox", { name: /profil actif/i })).not.toBeInTheDocument();
  });

  it("serveur injoignable : écran de connexion avec l'URL de l'API", async () => {
    vi.mocked(getAuthStatus).mockRejectedValue(new Error("down"));
    render(
      <MemoryRouter>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByLabelText("URL de base de l'API")).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("un 401 ramène à l'écran de connexion", async () => {
    vi.mocked(getAuthStatus).mockResolvedValueOnce({
      authRequired: true, authenticated: true, username: "admin",
      accountsLoginEnabled: true, accountsBootstrapAvailable: false, accountsExist: true,
    });
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    expect(await screen.findByRole("link", { name: /Bibliothèque/i })).toBeInTheDocument();

    vi.mocked(getAuthStatus).mockResolvedValue({
      authRequired: true, authenticated: false, username: null,
      accountsLoginEnabled: true, accountsBootstrapAvailable: false, accountsExist: true,
    });
    act(() => {
      window.dispatchEvent(new Event("nfogen:unauthorized"));
    });
    expect(await screen.findByRole("button", { name: "Continuer" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: /Bibliothèque/i })).not.toBeInTheDocument();
  });

  it("connecté avec auth requise : « Se déconnecter » ferme la session et ramène à la connexion", async () => {
    vi.mocked(getAuthStatus).mockResolvedValueOnce({
      authRequired: true, authenticated: true, username: "admin",
      accountsLoginEnabled: true, accountsBootstrapAvailable: false, accountsExist: true,
    });
    vi.mocked(logout).mockResolvedValue();
    render(
      <MemoryRouter initialEntries={["/library"]}>
        <App />
      </MemoryRouter>,
    );
    vi.mocked(getAuthStatus).mockResolvedValue({
      authRequired: true, authenticated: false, username: null,
      accountsLoginEnabled: true, accountsBootstrapAvailable: false, accountsExist: true,
    });
    (await screen.findByRole("button", { name: "Se déconnecter" })).click();
    await waitFor(() => expect(logout).toHaveBeenCalled());
    expect(await screen.findByRole("button", { name: "Continuer" })).toBeInTheDocument();
  });
});
