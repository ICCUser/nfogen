import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import SettingsPage from "./SettingsPage";
import { ProfileProvider } from "../ProfileContext";
import { ApiError } from "../api/types";
import type { GapscanConfig } from "../api/types";

vi.mock("../api/client", () => ({
  UNAUTHORIZED_EVENT: "nfogen:unauthorized",
  createAccount: vi.fn(),
  deleteAccount: vi.fn(),
  listAccounts: vi.fn(),
  listApiKeys: vi.fn(),
  resetTotp: vi.fn(),
  regenerateRecoveryCodes: vi.fn(),
  listAllProfiles: vi.fn(),
  readManagedProfile: vi.fn(),
  gapscanConfig: vi.fn(),
  gapscanConfigWrite: vi.fn(),
}));
vi.mock("../api/settings", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api/settings")>();
  return { ...actual, getAuthStatus: vi.fn(), logout: vi.fn() };
});

import {
  gapscanConfig,
  gapscanConfigWrite,
  listAccounts,
  listAllProfiles,
  listApiKeys,
  readManagedProfile,
  regenerateRecoveryCodes,
  resetTotp,
} from "../api/client";
import { getAuthStatus, logout } from "../api/settings";

const UNAUTHENTICATED = {
  authRequired: true,
  authenticated: false,
  username: null,
  accountsLoginEnabled: false,
  accountsBootstrapAvailable: false,
  accountsExist: true,
};

const CONFIGURED: GapscanConfig = {
  profile: "c411",
  tracker_configured: true,
  tracker_base_url: "https://c411.org",
  sonarr_configured: true,
  sonarr_url: "http://sonarr.local:8989",
  radarr_configured: true,
  radarr_url: "http://radarr.local:7878",
  sonarr_path_mappings: {},
  radarr_path_mappings: {},
  tracker_announce_url_configured: false,
  staging_dir: null,
  qbittorrent_configured: false,
  qbittorrent_url: null,
  qbittorrent_verify_ssl: true,
  tmdb_configured: false,
  auto_seed: false,
};

function renderPage() {
  return render(
    <ProfileProvider>
      <SettingsPage />
    </ProfileProvider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.mocked(listAllProfiles).mockResolvedValue({ c411: ["video"] });
  vi.mocked(readManagedProfile).mockResolvedValue({
    name: "c411", rules: { tracker: { display_name: "C411" } }, templates: {},
  });
  vi.mocked(gapscanConfig).mockResolvedValue(CONFIGURED);
  vi.mocked(listApiKeys).mockResolvedValue({ configured: false, keys: [], envToken: false });
  vi.mocked(getAuthStatus).mockResolvedValue(UNAUTHENTICATED);
});

afterEach(() => vi.resetAllMocks());

it("organise les sections en grille 2 colonnes, sans conteneur max-w-lg racine", async () => {
  renderPage();
  await screen.findByText("Réglages de connexion");

  const root = screen.getByText("Réglages de connexion").closest("div.grid");
  expect(root).not.toBeNull();
  expect(root?.className).not.toContain("max-w-lg");
});

const AUTHENTICATED = {
  authRequired: true,
  authenticated: true,
  username: "alice",
  accountsLoginEnabled: true,
  accountsBootstrapAvailable: false,
  accountsExist: true,
};

describe("SettingsPage - comptes", () => {
  beforeEach(() => {
    vi.mocked(getAuthStatus).mockResolvedValue(AUTHENTICATED);
    vi.mocked(listAccounts).mockResolvedValue([
      { username: "alice", totpEnabled: true },
      { username: "bob", totpEnabled: false },
    ]);
  });

  it("liste les comptes avec l'état TOTP", async () => {
    renderPage();

    expect(await screen.findByText("alice")).toBeInTheDocument();
    expect(screen.getByText("bob")).toBeInTheDocument();
    expect(screen.getByText("TOTP actif")).toBeInTheDocument();
    expect(screen.getByText("TOTP à activer")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Se déconnecter" })).toBeInTheDocument();
    expect(screen.queryByText(/token/i)).not.toBeInTheDocument();
  });

  it("réinitialiser le TOTP demande un code", async () => {
    const user = userEvent.setup();
    vi.mocked(resetTotp).mockResolvedValue(undefined);
    renderPage();
    await screen.findByText("bob");

    await user.click(screen.getByRole("button", { name: "Réinitialiser le TOTP de bob" }));
    expect(resetTotp).not.toHaveBeenCalled();
    await user.type(screen.getByLabelText("Code de vérification"), "123456");
    await user.click(screen.getByRole("button", { name: "Confirmer" }));

    expect(resetTotp).toHaveBeenCalledWith("bob", "123456");
  });

  it("prévient qu'on sera déconnecté en réinitialisant son propre TOTP", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("alice");

    await user.click(screen.getByRole("button", { name: "Réinitialiser le TOTP de alice" }));

    expect(screen.getByText(/vous serez déconnecté/i)).toBeInTheDocument();
  });

  it("affiche l'erreur d'un code de vérification invalide", async () => {
    const user = userEvent.setup();
    vi.mocked(resetTotp).mockRejectedValue(new ApiError(403, "Code de vérification invalide."));
    renderPage();
    await screen.findByText("bob");

    await user.click(screen.getByRole("button", { name: "Réinitialiser le TOTP de bob" }));
    await user.type(screen.getByLabelText("Code de vérification"), "000000");
    await user.click(screen.getByRole("button", { name: "Confirmer" }));

    expect(
      await screen.findByText(
        "Code refusé : attendez le code suivant de votre application (un code ne sert qu'une fois).",
      ),
    ).toBeInTheDocument();
  });

  it("« Se déconnecter » prévient l'application pour revenir à l'écran de connexion", async () => {
    const user = userEvent.setup();
    vi.mocked(logout).mockResolvedValue();
    const onUnauthorized = vi.fn();
    window.addEventListener("nfogen:unauthorized", onUnauthorized);
    try {
      renderPage();
      await screen.findByText("alice");
      await user.click(screen.getByRole("button", { name: "Se déconnecter" }));
      await waitFor(() => expect(onUnauthorized).toHaveBeenCalled());
      expect(logout).toHaveBeenCalled();
    } finally {
      window.removeEventListener("nfogen:unauthorized", onUnauthorized);
    }
  });

  it("n'évoque plus de secret partagé entre comptes", async () => {
    renderPage();
    await screen.findByText("alice");
    expect(screen.queryByText(/secret des autres/)).not.toBeInTheDocument();
  });

  it("régénère et affiche les codes de secours", async () => {
    const user = userEvent.setup();
    vi.mocked(regenerateRecoveryCodes).mockResolvedValue(["aaaa-1111", "bbbb-2222"]);
    renderPage();
    await screen.findByText("alice");

    await user.click(screen.getByRole("button", { name: "Régénérer mes codes de secours" }));
    await user.type(screen.getByLabelText("Code de vérification"), "654321");
    await user.click(screen.getByRole("button", { name: "Confirmer" }));

    expect(regenerateRecoveryCodes).toHaveBeenCalledWith("654321");
    expect(await screen.findByText("aaaa-1111")).toBeInTheDocument();
    expect(screen.getByText("bbbb-2222")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Télécharger .txt" })).toBeInTheDocument();
  });
});

describe("SettingsPage - configuration globale (Sonarr/Radarr/qBittorrent/TMDB)", () => {
  /* Ce panneau vivait auparavant sur
   * LibraryPage -- migre ici car independant du profil de tracker actif
   * (voir LibraryPage.test.tsx pour le panneau "Configuration du profil"
   * qui, lui, reste sur Bibliotheque). */
  it("enregistre Sonarr via le formulaire de configuration globale", async () => {
    const user = userEvent.setup();
    vi.mocked(gapscanConfigWrite).mockResolvedValue({
      ...CONFIGURED, sonarr_url: "http://sonarr.local:8989",
    });

    renderPage();
    await user.click(await screen.findByRole("button", { name: /Configuration globale/ }));

    const sonarrUrlInput = screen.getByLabelText("URL Sonarr");
    await user.clear(sonarrUrlInput);
    await user.type(sonarrUrlInput, "http://sonarr.local:8989");
    await user.type(screen.getByLabelText("Clé API Sonarr"), "sk-123");
    // Deux boutons "Enregistrer" sur la page (URL de base API + config
    // globale) -- celui de la config globale est le dernier du DOM.
    await user.click(screen.getAllByRole("button", { name: "Enregistrer" }).at(-1)!);

    expect(gapscanConfigWrite).toHaveBeenCalledWith(
      expect.objectContaining({ sonarr_url: "http://sonarr.local:8989", sonarr_api_key: "sk-123" }),
      "c411",
    );
    expect(await screen.findByText("Enregistré.")).toBeInTheDocument();
  });

  it("enregistre la configuration qBittorrent via le formulaire de configuration globale", async () => {
    const user = userEvent.setup();
    vi.mocked(gapscanConfigWrite).mockResolvedValue({
      ...CONFIGURED, qbittorrent_configured: true, qbittorrent_url: "http://qbittorrent.local:8080",
    });

    renderPage();
    await user.click(await screen.findByRole("button", { name: /Configuration globale/ }));

    await user.type(screen.getByLabelText("URL qBittorrent"), "http://qbittorrent.local:8080");
    await user.type(screen.getByLabelText("Utilisateur qBittorrent"), "admin");
    await user.type(screen.getByLabelText("Mot de passe qBittorrent"), "secret");
    // Deux boutons "Enregistrer" sur la page (URL de base API + config
    // globale) -- celui de la config globale est le dernier du DOM.
    await user.click(screen.getAllByRole("button", { name: "Enregistrer" }).at(-1)!);

    expect(gapscanConfigWrite).toHaveBeenCalledWith(
      expect.objectContaining({
        qbittorrent_url: "http://qbittorrent.local:8080",
        qbittorrent_username: "admin",
        qbittorrent_password: "secret",
        qbittorrent_verify_ssl: true,
      }),
      "c411",
    );
  });

  it("decoche la verification SSL qBittorrent -- envoie qbittorrent_verify_ssl: false", async () => {
    const user = userEvent.setup();
    vi.mocked(gapscanConfigWrite).mockResolvedValue(CONFIGURED);

    renderPage();
    await user.click(await screen.findByRole("button", { name: /Configuration globale/ }));
    await user.click(screen.getByLabelText(/Vérifier le certificat SSL de qBittorrent/));
    // Deux boutons "Enregistrer" sur la page (URL de base API + config
    // globale) -- celui de la config globale est le dernier du DOM.
    await user.click(screen.getAllByRole("button", { name: "Enregistrer" }).at(-1)!);

    expect(gapscanConfigWrite).toHaveBeenCalledWith(
      expect.objectContaining({ qbittorrent_verify_ssl: false }),
      "c411",
    );
  });

  it("Réglages envoie auto_seed", async () => {
    const user = userEvent.setup();
    vi.mocked(gapscanConfigWrite).mockResolvedValue({ ...CONFIGURED, auto_seed: true });

    renderPage();
    await user.click(await screen.findByRole("button", { name: /Configuration globale/ }));
    await user.click(screen.getByLabelText("Seeder automatiquement chaque titre dès sa mise en scène"));
    await user.click(screen.getAllByRole("button", { name: "Enregistrer" }).at(-1)!);

    expect(gapscanConfigWrite).toHaveBeenCalledWith(expect.objectContaining({ auto_seed: true }), "c411");
  });

  it("enregistre la cle API TMDB via le formulaire de configuration globale", async () => {
    const user = userEvent.setup();
    vi.mocked(gapscanConfigWrite).mockResolvedValue({ ...CONFIGURED, tmdb_configured: true });

    renderPage();
    await user.click(await screen.findByRole("button", { name: /Configuration globale/ }));
    await user.type(screen.getByLabelText("Clé API TMDB"), "tmdb-secret");
    // Deux boutons "Enregistrer" sur la page (URL de base API + config
    // globale) -- celui de la config globale est le dernier du DOM.
    await user.click(screen.getAllByRole("button", { name: "Enregistrer" }).at(-1)!);

    expect(gapscanConfigWrite).toHaveBeenCalledWith(
      expect.objectContaining({ tmdb_api_key: "tmdb-secret" }),
      "c411",
    );
  });

  it("deplie automatiquement le panneau si ni Sonarr ni Radarr ne sont configures", async () => {
    vi.mocked(gapscanConfig).mockResolvedValue({
      ...CONFIGURED, sonarr_configured: false, sonarr_url: null, radarr_configured: false, radarr_url: null,
    });

    renderPage();

    expect(await screen.findByLabelText("URL Sonarr")).toBeInTheDocument();
  });
});
