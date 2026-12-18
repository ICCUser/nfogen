import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../api/settings", () => ({
  getBaseUrl: vi.fn(),
  setBaseUrl: vi.fn(),
  loginPassword: vi.fn(),
  loginTotp: vi.fn(),
  totpSetup: vi.fn(),
  totpConfirm: vi.fn(),
}));
vi.mock("../api/client", () => ({ createAccount: vi.fn() }));

import { createAccount } from "../api/client";
import type { AuthStatus } from "../api/settings";
import { getBaseUrl, loginPassword, loginTotp, setBaseUrl, totpConfirm, totpSetup } from "../api/settings";
import { ApiError } from "../api/types";
import LoginPage from "./LoginPage";

const STATUS: AuthStatus = {
  authRequired: true,
  authenticated: false,
  username: null,
  accountsLoginEnabled: true,
  accountsBootstrapAvailable: false,
  accountsExist: true,
};

const EXPIRED = "Étape de connexion expirée, recommencez.";

async function fillPassword(user: ReturnType<typeof userEvent.setup>) {
  await user.type(screen.getByLabelText("Identifiant"), "admin");
  await user.type(screen.getByLabelText("Mot de passe"), "hunter2hunter2");
  await user.click(screen.getByRole("button", { name: "Continuer" }));
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(getBaseUrl).mockReturnValue("/api");
});

describe("LoginPage", () => {
  it("enchaîne mot de passe puis code TOTP", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp", challenge: "ch1" });
    vi.mocked(loginTotp).mockResolvedValue();
    const onAuthenticated = vi.fn();
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={onAuthenticated} />);

    await fillPassword(user);
    expect(loginPassword).toHaveBeenCalledWith("admin", "hunter2hunter2");

    const code = await screen.findByLabelText("Code de vérification");
    expect(code).toHaveAttribute("inputmode", "numeric");
    expect(code).toHaveAttribute("autocomplete", "one-time-code");
    expect(code).toHaveFocus();
    await user.type(code, "482913");
    await user.click(screen.getByRole("button", { name: "Se connecter" }));

    await waitFor(() => expect(loginTotp).toHaveBeenCalledWith("ch1", "482913"));
    await waitFor(() => expect(onAuthenticated).toHaveBeenCalled());
  });

  it("force l'enrôlement puis montre 8 codes de secours", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp_setup", challenge: "ch2" });
    vi.mocked(totpSetup).mockResolvedValue({
      secret: "JBSWY3DPEHPK3PXP",
      otpauthUri: "otpauth://totp/x",
      qrDataUri: "data:image/png;base64,AAA",
    });
    const codes = ["AAAA-0001", "AAAA-0002", "AAAA-0003", "AAAA-0004", "AAAA-0005", "AAAA-0006", "AAAA-0007", "AAAA-0008"];
    vi.mocked(totpConfirm).mockResolvedValue(codes);
    const onAuthenticated = vi.fn();
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={onAuthenticated} />);

    await fillPassword(user);
    expect(await screen.findByAltText("QR code à scanner")).toHaveAttribute("src", "data:image/png;base64,AAA");
    expect(screen.getByText("JBSW Y3DP EHPK 3PXP")).toBeInTheDocument();
    expect(totpSetup).toHaveBeenCalledWith("ch2");

    await user.type(screen.getByLabelText("Premier code"), "123456");
    await user.click(screen.getByRole("button", { name: "Activer" }));
    await waitFor(() => expect(totpConfirm).toHaveBeenCalledWith("ch2", "123456"));

    for (const c of codes) expect(await screen.findByText(c)).toBeInTheDocument();
    const enter = screen.getByRole("button", { name: "Entrer dans NFOGen.nfo" });
    expect(enter).toBeDisabled();
    await user.click(screen.getByLabelText("Je les ai mis de côté"));
    expect(enter).toBeEnabled();
    await user.click(enter);
    expect(onAuthenticated).toHaveBeenCalled();
  });

  it("accepte un code de secours", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp", challenge: "ch3" });
    vi.mocked(loginTotp).mockResolvedValue();
    const onAuthenticated = vi.fn();
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={onAuthenticated} />);

    await fillPassword(user);
    await user.click(await screen.findByRole("button", { name: "Utiliser un code de secours" }));
    const field = screen.getByLabelText("Code de secours");
    expect(field).not.toHaveAttribute("maxlength");
    await user.type(field, "7KQ2-M9XA");
    await user.click(screen.getByRole("button", { name: "Se connecter" }));

    await waitFor(() => expect(loginTotp).toHaveBeenCalledWith("ch3", "7KQ2-M9XA"));
    await waitFor(() => expect(onAuthenticated).toHaveBeenCalled());
  });

  it("revient à l'étape 1 sur challenge expiré", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp", challenge: "ch4" });
    vi.mocked(loginTotp).mockRejectedValue(new ApiError(401, EXPIRED));
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={vi.fn()} />);

    await fillPassword(user);
    await user.type(await screen.findByLabelText("Code de vérification"), "000000");
    await user.click(screen.getByRole("button", { name: "Se connecter" }));

    expect(await screen.findByText(EXPIRED)).toBeInTheDocument();
    expect(screen.getByLabelText("Identifiant")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Continuer" })).toBeInTheDocument();
  });

  it("reste sur l'étape du code avec le message sur un mauvais code", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp", challenge: "ch5" });
    vi.mocked(loginTotp).mockRejectedValue(new ApiError(401, "Code invalide."));
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={vi.fn()} />);

    await fillPassword(user);
    await user.type(await screen.findByLabelText("Code de vérification"), "111111");
    await user.click(screen.getByRole("button", { name: "Se connecter" }));

    expect(await screen.findByText("Code invalide.")).toBeInTheDocument();
    expect(screen.getByLabelText("Code de vérification")).toBeInTheDocument();
  });

  it("propose la création du premier compte", async () => {
    vi.mocked(createAccount).mockResolvedValue();
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp_setup", challenge: "ch6" });
    vi.mocked(totpSetup).mockResolvedValue({ secret: "ABCD", otpauthUri: "o", qrDataUri: "data:x" });
    const user = userEvent.setup();
    render(<LoginPage status={{ ...STATUS, accountsBootstrapAvailable: true }} onAuthenticated={vi.fn()} />);

    expect(screen.getByRole("heading", { name: "Créer le premier compte" })).toBeInTheDocument();
    await user.type(screen.getByLabelText("Identifiant"), "admin");
    await user.type(screen.getByLabelText("Mot de passe"), "motdepasse-long-1");
    await user.type(screen.getByLabelText("Confirmer le mot de passe"), "different");
    await user.click(screen.getByRole("button", { name: "Créer le compte" }));
    expect(createAccount).not.toHaveBeenCalled();
    expect(await screen.findByText("Les mots de passe ne correspondent pas.")).toBeInTheDocument();

    await user.clear(screen.getByLabelText("Confirmer le mot de passe"));
    await user.type(screen.getByLabelText("Confirmer le mot de passe"), "motdepasse-long-1");
    await user.click(screen.getByRole("button", { name: "Créer le compte" }));

    await waitFor(() => expect(createAccount).toHaveBeenCalledWith("admin", "motdepasse-long-1"));
    // Puis connexion pré-remplie : on enchaîne directement sur l'étape suivante via Continuer.
    expect(await screen.findByLabelText("Identifiant")).toHaveValue("admin");
    expect(screen.getByLabelText("Mot de passe")).toHaveValue("motdepasse-long-1");
  });

  it("explique qu'aucune connexion web n'est possible sans fichier de comptes", () => {
    render(<LoginPage status={{ ...STATUS, accountsLoginEnabled: false }} onAuthenticated={vi.fn()} />);
    expect(screen.getByText(/Aucune connexion web possible sans NFOGEN_ACCOUNTS_FILE/)).toBeInTheDocument();
    expect(screen.getByText(/nfogen accounts create/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continuer" })).not.toBeInTheDocument();
  });

  it("compte absent malgré le fichier : indique la commande au lieu d'un formulaire inutile", () => {
    render(<LoginPage status={{ ...STATUS, accountsExist: false }} onAuthenticated={vi.fn()} />);
    expect(screen.getByText(/Aucun compte n'existe encore/)).toBeInTheDocument();
    expect(screen.getByText(/nfogen accounts create/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Continuer" })).not.toBeInTheDocument();
  });

  it("code collé « 123 456 » : espaces retirés, rien n'est tronqué", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp", challenge: "ch7" });
    vi.mocked(loginTotp).mockResolvedValue();
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={vi.fn()} />);

    await fillPassword(user);
    const code = await screen.findByLabelText("Code de vérification");
    const submit = screen.getByRole("button", { name: "Se connecter" });
    expect(submit).toBeDisabled();
    await user.click(code);
    await user.paste("123 456");
    expect(code).toHaveValue("123456");
    expect(submit).toBeEnabled();
    await user.click(submit);
    await waitFor(() => expect(loginTotp).toHaveBeenCalledWith("ch7", "123456"));
  });

  it("enrôlement : champ du premier code focalisé, bouton inactif tant qu'il est vide, rappel de supprimer l'entrée scannée", async () => {
    vi.mocked(loginPassword).mockResolvedValue({ step: "totp_setup", challenge: "ch8" });
    vi.mocked(totpSetup).mockResolvedValue({ secret: "ABCD", otpauthUri: "o", qrDataUri: "data:x" });
    const user = userEvent.setup();
    render(<LoginPage status={STATUS} onAuthenticated={vi.fn()} />);

    await fillPassword(user);
    const field = await screen.findByLabelText("Premier code");
    expect(field).toHaveFocus();
    await screen.findByAltText("QR code à scanner");
    expect(screen.getByRole("button", { name: "Activer" })).toBeDisabled();
    expect(
      screen.getByText("Si vous recommencez, supprimez d'abord l'entrée déjà scannée dans votre application."),
    ).toBeInTheDocument();
    await user.type(field, "12a3 456");
    expect(field).toHaveValue("123456");
    expect(screen.getByRole("button", { name: "Activer" })).toBeEnabled();
  });

  it("serveur injoignable : URL modifiable et Réessayer", async () => {
    vi.mocked(getBaseUrl).mockReturnValue("/api");
    const onAuthenticated = vi.fn();
    const user = userEvent.setup();
    render(<LoginPage status={null} onAuthenticated={onAuthenticated} />);

    const url = screen.getByLabelText("URL de base de l'API");
    expect(url).toHaveValue("/api");
    await user.clear(url);
    await user.type(url, "https://nfo.example/api");
    await user.click(screen.getByRole("button", { name: "Réessayer" }));

    expect(setBaseUrl).toHaveBeenCalledWith("https://nfo.example/api");
    expect(onAuthenticated).toHaveBeenCalled();
  });
});
