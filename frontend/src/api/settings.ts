// Reglages de connexion a l'API. L'URL de base seule est persistee en
// localStorage (pas sensible) ; le token API ne transite plus jamais par du
// stockage navigateur lisible en JavaScript -- POST /login pose un cookie de
// session httpOnly cote serveur (nfogen/api.py), que ce module n'a jamais
// besoin de lire. Avant ce changement, le token vivait en clair dans
// localStorage (alerte CodeQL "Clear text storage of sensitive
// information"), accessible a tout script s'executant sur la page.

import { request } from "./client";
import { ApiError } from "./types";

const BASE_URL_KEY = "nfogen.apiBaseUrl";

// En dev (`vite dev`) : "/api", proxy vers http://localhost:8000 (vite.config.ts).
// En production (`vite build`, ce que sert NFOGEN_FRONTEND_DIST) : chaine
// vide (meme origine, sans prefixe) -- nfogen/api.py monte ses routes SANS
// prefixe /api (`/profiles`, `/generate`...), donc "/api/xxx" n'existe pas
// et retombe sur le SPA fallback (index.html au lieu du JSON attendu),
// silencieusement (200 OK, juste le mauvais contenu) : c'est ce qui cassait
// le deploiement natif (scripts/install.sh) des le premier chargement, sans
// configuration manuelle prealable dans Reglages. `import.meta.env.DEV` est
// injecte par Vite au build, distingue les deux cas sans variable a definir.
// Si le frontend est servi separement de l'API (reverse-proxy sur un autre
// domaine/port), configurez l'URL reelle dans Reglages (prioritaire, stocke
// en localStorage).
const DEFAULT_BASE_URL = import.meta.env.DEV ? "/api" : "";

export function getBaseUrl(): string {
  // `??` (pas `||`) : une chaine vide explicitement enregistree (meme
  // origine, sans prefixe -- exactement la valeur qu'il faut pouvoir
  // restaurer manuellement depuis Reglages si un ancien "/api" est reste
  // enregistre) ne doit pas etre reinterpretee comme "rien n'est enregistre".
  // `localStorage.getItem` renvoie `null` (jamais `""`) quand la cle est
  // absente, donc `??` distingue bien les deux cas.
  return localStorage.getItem(BASE_URL_KEY) ?? DEFAULT_BASE_URL;
}

export function setBaseUrl(value: string): void {
  localStorage.setItem(BASE_URL_KEY, value);
}

export interface AuthStatus {
  authRequired: boolean;
  authenticated: boolean;
  /** Compte connecte (null si non connecte ou sans compte nomme). */
  username: string | null;
  /** Des comptes nommes (NFOGEN_ACCOUNTS_FILE) peuvent etre utilises pour se connecter. */
  accountsLoginEnabled: boolean;
  /** Aucun compte n'existe encore et rien d'autre ne protege l'instance :
   * le tout premier compte peut etre cree sans etre connecte. */
  accountsBootstrapAvailable: boolean;
  /** Au moins un compte nomme existe (sans en connaitre les noms). */
  accountsExist: boolean;
}

export async function getAuthStatus(): Promise<AuthStatus> {
  let resp: Response;
  try {
    resp = await fetch(`${getBaseUrl()}/auth/status`, { credentials: "include" });
  } catch {
    throw new ApiError(0, "Serveur injoignable.");
  }
  if (!resp.ok) throw new ApiError(resp.status, resp.statusText || "Réponse inattendue du serveur.");
  const body = (await resp.json()) as {
    auth_required: boolean;
    authenticated: boolean;
    username: string | null;
    accounts_login_enabled: boolean;
    accounts_bootstrap_available: boolean;
    accounts_exist: boolean;
  };
  return {
    authRequired: body.auth_required,
    authenticated: body.authenticated,
    username: body.username ?? null,
    accountsLoginEnabled: body.accounts_login_enabled,
    accountsBootstrapAvailable: body.accounts_bootstrap_available,
    accountsExist: body.accounts_exist,
  };
}

function post<T>(path: string, payload: unknown): Promise<T> {
  return request<T>(path, { method: "POST", body: JSON.stringify(payload) });
}

/** Etape 1 : verifie le mot de passe ; renvoie un challenge a presenter a
 * l'etape TOTP (code) ou d'enrolement (totp_setup). Aucun cookie pose ici. */
export function loginPassword(
  username: string,
  password: string,
): Promise<{ step: "totp" | "totp_setup"; challenge: string }> {
  return post("/login", { username, password });
}

/** Etape 2 : verifie le code TOTP (ou de secours) ; pose le cookie de session. */
export async function loginTotp(challenge: string, code: string): Promise<void> {
  await post("/login/totp", { challenge, code });
}

/** Enrolement : genere le secret TOTP et le QR code. */
export async function totpSetup(
  challenge: string,
): Promise<{ secret: string; otpauthUri: string; qrDataUri: string }> {
  const body = await post<{ secret: string; otpauth_uri: string; qr_data_uri: string }>(
    "/login/totp/setup",
    { challenge },
  );
  return { secret: body.secret, otpauthUri: body.otpauth_uri, qrDataUri: body.qr_data_uri };
}

/** Enrolement : confirme le premier code ; pose le cookie et renvoie les codes de secours. */
export async function totpConfirm(challenge: string, code: string): Promise<string[]> {
  const body = await post<{ recovery_codes: string[] }>("/login/totp/confirm", { challenge, code });
  return body.recovery_codes;
}

export async function logout(): Promise<void> {
  await fetch(`${getBaseUrl()}/logout`, { method: "POST", credentials: "include" });
}
