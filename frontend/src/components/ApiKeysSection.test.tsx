import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "../api/types";
import ApiKeysSection from "./ApiKeysSection";

vi.mock("../api/client", () => ({
  listApiKeys: vi.fn(),
  createApiKey: vi.fn(),
  revokeApiKey: vi.fn(),
}));
import { createApiKey, listApiKeys, revokeApiKey } from "../api/client";

const KEY = {
  id: "ab12",
  name: "Radarr",
  prefix: "nfogen_AbCdE",
  createdAt: "2026-01-02T03:04:05+00:00",
  createdBy: "alice",
  lastUsedAt: null as string | null,
};

function state(over: Partial<{ configured: boolean; envToken: boolean; keys: (typeof KEY)[] }> = {}) {
  vi.mocked(listApiKeys).mockResolvedValue({ configured: true, envToken: false, keys: [], ...over });
}

beforeEach(() => {
  vi.resetAllMocks();
});

describe("ApiKeysSection", () => {
  it("non configure : explique NFOGEN_API_KEYS_FILE, pas de bouton Creer", async () => {
    state({ configured: false });
    render(<ApiKeysSection currentUser="alice" />);
    expect(await screen.findByText(/NFOGEN_API_KEYS_FILE/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Créer/ })).toBeNull();
  });

  it("jeton d'environnement : ligne non revocable", async () => {
    state({ envToken: true });
    render(<ApiKeysSection currentUser="alice" />);
    const line = await screen.findByText(/NFOGEN_API_TOKEN/);
    expect(line.textContent).toMatch(/non révocable/);
  });

  it("derniere utilisation absente : jamais", async () => {
    state({ keys: [KEY] });
    render(<ApiKeysSection currentUser="alice" />);
    expect(await screen.findByText("Radarr")).toBeInTheDocument();
    expect(screen.getByText(/jamais/)).toBeInTheDocument();
  });

  it("creation : code, secret affiche une fois puis efface du DOM", async () => {
    state();
    vi.mocked(createApiKey).mockResolvedValue({ key: KEY, secret: "nfogen_SECRET_VALUE" });
    render(<ApiKeysSection currentUser="alice" />);
    await userEvent.type(await screen.findByLabelText("Nom de la clé"), "Radarr");
    await userEvent.click(screen.getByRole("button", { name: "Créer" }));
    await userEvent.type(screen.getByLabelText("Code de vérification"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Confirmer" }));

    expect(createApiKey).toHaveBeenCalledWith("Radarr", "123456");
    expect(await screen.findByText("nfogen_SECRET_VALUE")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Copier" })).toBeInTheDocument();
    expect(screen.getByText(/ne sera plus affichée/)).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Fermer" }));
    expect(screen.queryByText("nfogen_SECRET_VALUE")).toBeNull();
  });

  it("revocation : confirmation, puis code, puis revokeApiKey", async () => {
    state({ keys: [KEY] });
    vi.mocked(revokeApiKey).mockResolvedValue(undefined);
    render(<ApiKeysSection currentUser="alice" />);
    await userEvent.click(await screen.findByRole("button", { name: "Révoquer" }));
    expect(revokeApiKey).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "Oui, révoquer" }));
    await userEvent.type(screen.getByLabelText("Code de vérification"), "654321");
    await userEvent.click(screen.getByRole("button", { name: "Confirmer" }));
    expect(revokeApiKey).toHaveBeenCalledWith("ab12", "654321");
  });

  it("revoquer une autre cle ne efface pas le secret fraichement cree", async () => {
    state({ keys: [KEY] });
    vi.mocked(createApiKey).mockResolvedValue({ key: KEY, secret: "nfogen_SECRET_VALUE" });
    render(<ApiKeysSection currentUser="alice" />);
    await userEvent.type(await screen.findByLabelText("Nom de la clé"), "Sonarr");
    await userEvent.click(screen.getByRole("button", { name: "Créer" }));
    await userEvent.type(screen.getByLabelText("Code de vérification"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Confirmer" }));
    expect(await screen.findByText("nfogen_SECRET_VALUE")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Révoquer" }));
    await userEvent.click(screen.getByRole("button", { name: "Oui, révoquer" }));
    expect(screen.getByText(/Révocation de la clé/)).toBeInTheDocument();
    expect(screen.getByText("nfogen_SECRET_VALUE")).toBeInTheDocument();
  });

  it("403 : message attendez le code suivant", async () => {
    state();
    vi.mocked(createApiKey).mockRejectedValue(new ApiError(403, "Code invalide"));
    render(<ApiKeysSection currentUser="alice" />);
    await userEvent.type(await screen.findByLabelText("Nom de la clé"), "Radarr");
    await userEvent.click(screen.getByRole("button", { name: "Créer" }));
    await userEvent.type(screen.getByLabelText("Code de vérification"), "123456");
    await userEvent.click(screen.getByRole("button", { name: "Confirmer" }));
    expect(await screen.findByText(/attendez le code suivant/)).toBeInTheDocument();
  });

  it("validation desactivee sans code, le champ ne garde que les chiffres", async () => {
    state();
    render(<ApiKeysSection currentUser="alice" />);
    await userEvent.type(await screen.findByLabelText("Nom de la clé"), "Radarr");
    await userEvent.click(screen.getByRole("button", { name: "Créer" }));
    expect(screen.getByRole("button", { name: "Confirmer" })).toBeDisabled();
    const input = screen.getByLabelText("Code de vérification") as HTMLInputElement;
    await userEvent.type(input, "12a3 4b");
    expect(input.value).toBe("1234");
    expect(screen.getByRole("button", { name: "Confirmer" })).toBeEnabled();
  });
});
