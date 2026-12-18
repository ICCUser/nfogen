import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { UNAUTHORIZED_EVENT, listAccounts, regenerateRecoveryCodes, resetTotp } from "./client";
import {
  getAuthStatus,
  getBaseUrl,
  loginPassword,
  loginTotp,
  logout,
  setBaseUrl,
  totpConfirm,
  totpSetup,
} from "./settings";
import { ApiError } from "./types";

function fakeResponse(body: unknown, init: { ok?: boolean; status?: number } = {}): Response {
  const ok = init.ok ?? true;
  return new Response(JSON.stringify(body), {
    status: init.status ?? (ok ? 200 : 400),
    headers: { "content-type": "application/json" },
  });
}

describe("getBaseUrl / setBaseUrl", () => {
  beforeEach(() => localStorage.clear());

  it("defaults to /api in dev (import.meta.env.DEV, matches vite dev's proxy)", () => {
    expect(getBaseUrl()).toBe("/api");
  });

  it("round-trips a value through localStorage", () => {
    setBaseUrl("https://example.test/api");
    expect(getBaseUrl()).toBe("https://example.test/api");
  });

  it("an explicitly saved empty string is honored, not silently replaced by the default", () => {
    // Cas reel : un utilisateur qui avait "/api" enregistre de longue date
    // (ancien defaut) doit pouvoir revenir manuellement a "meme origine" en
    // vidant le champ dans Reglages -- une chaine vide n'est PAS "rien
    // n'est enregistre" (`||` aurait retabli DEFAULT_BASE_URL a tort ; `??`
    // ne se declenche que sur `null`, ce que retourne getItem quand la cle
    // est vraiment absente).
    setBaseUrl("/api");
    expect(getBaseUrl()).toBe("/api");
    setBaseUrl("");
    expect(getBaseUrl()).toBe("");
  });
});

describe("DEFAULT_BASE_URL in a production build", () => {
  afterEach(() => vi.unstubAllEnvs());

  it("defaults to same-origin (no /api prefix), matching nfogen/api.py's unprefixed routes", async () => {
    // nfogen/api.py monte /profiles, /generate... SANS prefixe /api : servi
    // en un seul processus (NFOGEN_FRONTEND_DIST, scripts/install.sh), un
    // frontend qui garderait le prefixe /api de dev tomberait sur le SPA
    // fallback (index.html) au lieu du JSON attendu -- cause exacte d'un
    // crash de rendu observe en production (ProfilesListPage, "categories.join
    // is not a function") avant ce correctif.
    vi.stubEnv("DEV", false);
    vi.resetModules();
    const prodSettings = await import("./settings");
    localStorage.clear();
    expect(prodSettings.getBaseUrl()).toBe("");
  });
});

describe("getAuthStatus", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal("fetch", vi.fn());
  });
  afterEach(() => vi.unstubAllGlobals());

  it("maps the snake_case response to camelCase", async () => {
    vi.mocked(fetch).mockResolvedValue(
      fakeResponse({
        auth_required: true,
        authenticated: false,
        username: "alice",
        accounts_login_enabled: false,
        accounts_bootstrap_available: true,
        accounts_exist: true,
      }),
    );

    const status = await getAuthStatus();

    expect(status).toEqual({
      authRequired: true,
      authenticated: false,
      username: "alice",
      accountsLoginEnabled: false,
      accountsBootstrapAvailable: true,
      accountsExist: true,
    });
    expect(fetch).toHaveBeenCalledWith("/api/auth/status", { credentials: "include" });
  });

  it("throws ApiError with the HTTP status when the response is not ok", async () => {
    vi.mocked(fetch).mockResolvedValue(fakeResponse({ detail: "boom" }, { ok: false, status: 502 }));

    await expect(getAuthStatus()).rejects.toMatchObject({ status: 502 });
    await expect(getAuthStatus()).rejects.toBeInstanceOf(ApiError);
  });

  it("throws ApiError with status 0 on a network failure", async () => {
    vi.mocked(fetch).mockRejectedValue(new TypeError("Failed to fetch"));

    await expect(getAuthStatus()).rejects.toMatchObject({ status: 0 });
    await expect(getAuthStatus()).rejects.toBeInstanceOf(ApiError);
  });
});

describe("login flow", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal("fetch", vi.fn());
  });
  afterEach(() => vi.unstubAllGlobals());

  it("loginPassword posts credentials and returns step + challenge", async () => {
    vi.mocked(fetch).mockResolvedValue(fakeResponse({ step: "totp", challenge: "chal" }));

    const out = await loginPassword("alice", "pw");

    expect(out).toEqual({ step: "totp", challenge: "chal" });
    expect(fetch).toHaveBeenCalledWith(
      "/api/login",
      expect.objectContaining({
        method: "POST",
        credentials: "include",
        body: JSON.stringify({ username: "alice", password: "pw" }),
      }),
    );
  });

  it("raises ApiError with status and detail on 401", async () => {
    vi.mocked(fetch).mockResolvedValue(fakeResponse({ detail: "Code invalide." }, { ok: false, status: 401 }));

    const err = await loginTotp("chal", "000000").catch((e) => e);

    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(401);
    expect(err.message).toBe("Code invalide.");
  });

  it("loginTotp posts challenge and code", async () => {
    vi.mocked(fetch).mockResolvedValue(fakeResponse({ status: "ok" }));
    await loginTotp("chal", "123456");
    expect(fetch).toHaveBeenCalledWith(
      "/api/login/totp",
      expect.objectContaining({ body: JSON.stringify({ challenge: "chal", code: "123456" }) }),
    );
  });

  it("totpSetup maps snake_case to camelCase", async () => {
    vi.mocked(fetch).mockResolvedValue(
      fakeResponse({ secret: "S", otpauth_uri: "otpauth://x", qr_data_uri: "data:image/png;base64,AA" }),
    );
    expect(await totpSetup("chal")).toEqual({
      secret: "S",
      otpauthUri: "otpauth://x",
      qrDataUri: "data:image/png;base64,AA",
    });
  });

  it("totpConfirm returns the recovery codes", async () => {
    vi.mocked(fetch).mockResolvedValue(fakeResponse({ recovery_codes: ["a", "b"] }));
    expect(await totpConfirm("chal", "123456")).toEqual(["a", "b"]);
  });
});

describe("account helpers and unauthorized event", () => {
  beforeEach(() => {
    localStorage.clear();
    vi.stubGlobal("fetch", vi.fn());
  });
  afterEach(() => vi.unstubAllGlobals());

  it("listAccounts maps totp_enabled", async () => {
    vi.mocked(fetch).mockResolvedValue(fakeResponse([{ username: "a", totp_enabled: true }]));
    expect(await listAccounts()).toEqual([{ username: "a", totpEnabled: true }]);
  });

  it("resetTotp and regenerateRecoveryCodes call the right endpoints", async () => {
    vi.mocked(fetch).mockImplementation(async () => fakeResponse({ recovery_codes: ["x"] }));
    await resetTotp("bob", "123456");
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/accounts/bob/reset-totp");
    expect(await regenerateRecoveryCodes("123456")).toEqual(["x"]);
    expect(vi.mocked(fetch).mock.calls[1][0]).toBe("/api/account/recovery-codes");
  });

  it("emits nfogen:unauthorized on 401 but not on 403", async () => {
    const handler = vi.fn();
    window.addEventListener(UNAUTHORIZED_EVENT, handler);
    try {
      vi.mocked(fetch).mockResolvedValue(fakeResponse({ detail: "x" }, { ok: false, status: 403 }));
      await listAccounts().catch(() => undefined);
      expect(handler).not.toHaveBeenCalled();

      vi.mocked(fetch).mockResolvedValue(fakeResponse({ detail: "x" }, { ok: false, status: 401 }));
      await listAccounts().catch(() => undefined);
      expect(handler).toHaveBeenCalledTimes(1);
    } finally {
      window.removeEventListener(UNAUTHORIZED_EVENT, handler);
    }
  });
});

describe("logout", () => {
  beforeEach(() => vi.stubGlobal("fetch", vi.fn().mockResolvedValue(fakeResponse({}))));
  afterEach(() => vi.unstubAllGlobals());

  it("posts to /logout with credentials included", async () => {
    await logout();
    expect(fetch).toHaveBeenCalledWith("/api/logout", { method: "POST", credentials: "include" });
  });
});
