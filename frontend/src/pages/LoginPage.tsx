import { type FormEvent, type ReactNode, useEffect, useState } from "react";
import { createAccount } from "../api/client";
import {
  type AuthStatus,
  getBaseUrl,
  loginPassword,
  loginTotp,
  setBaseUrl,
  totpConfirm,
  totpSetup,
} from "../api/settings";
import { ApiError } from "../api/types";
import Button from "../components/Button";
import RecoveryCodes from "../components/RecoveryCodes";

/** Ecran de connexion plein page (pas de rail lateral) : mot de passe, puis
 * code TOTP (compte equipe) ou enrolement obligatoire + codes de secours.
 * `status === null` : le serveur n'a pas repondu a GET /auth/status.
 * `onAuthenticated` : l'appelant recharge le statut (aussi utilise par
 * "Reessayer"). */

/** Message exact du backend quand le challenge est inconnu ou expire. */
const CHALLENGE_EXPIRED = "Étape de connexion expirée, recommencez.";

type Step = "bootstrap" | "password" | "totp" | "setup" | "recovery";

const INPUT =
  "w-full rounded-md border border-line-strong bg-surface-2 px-2.5 py-2 text-sm text-ink placeholder:text-ink-faint";
const CODE_INPUT = `${INPUT} py-2.5 text-center font-mono text-xl tracking-[0.4em]`;
const LABEL = "mb-1 mt-3 block text-[13px] text-ink-dim";

function errorMessage(e: unknown): string {
  return e instanceof ApiError || e instanceof Error ? e.message : "Erreur inattendue.";
}

function Card({ subtitle, children }: { subtitle?: string; children: ReactNode }) {
  return (
    <div className="flex min-h-screen items-start justify-center bg-bg px-4 py-12 font-sans text-ink sm:items-center">
      <div className="w-full max-w-sm rounded-xl border border-line bg-surface p-6">
        <div className="mb-1 flex items-center gap-2.5 font-display text-xl font-bold">
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>
            NFOGen<span className="font-mono text-[15px] text-accent">.nfo</span>
          </span>
        </div>
        {subtitle && <div className="mb-4 text-xs text-ink-faint">{subtitle}</div>}
        {children}
      </div>
    </div>
  );
}

function ErrorLine({ message }: { message: string | null }) {
  if (!message) return null;
  return (
    <p role="alert" className="mt-3 rounded-md bg-crit-bg px-2.5 py-2 text-[13px] text-crit">
      {message}
    </p>
  );
}

/** Garde uniquement les chiffres (un code colle « 123 456 » reste entier), 6 au plus. */
function digitsOnly(value: string): string {
  return value.replace(/\D/g, "").slice(0, 6);
}

function chunk4(secret: string): string {
  return secret.replace(/\s+/g, "").replace(/(.{4})/g, "$1 ").trim();
}

export default function LoginPage({
  status,
  onAuthenticated,
}: {
  status: AuthStatus | null;
  onAuthenticated: () => void;
}) {
  const [step, setStep] = useState<Step>(status?.accountsBootstrapAvailable ? "bootstrap" : "password");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [password2, setPassword2] = useState("");
  const [challenge, setChallenge] = useState("");
  const [code, setCode] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [setup, setSetup] = useState<{ secret: string; qrDataUri: string } | null>(null);
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [baseUrl, setBaseUrlField] = useState(() => getBaseUrl());

  // Enrolement : le secret et le QR sont generes a l'arrivee sur l'etape.
  useEffect(() => {
    if (step !== "setup") return;
    let alive = true;
    totpSetup(challenge)
      .then((s) => alive && setSetup({ secret: s.secret, qrDataUri: s.qrDataUri }))
      .catch((e) => alive && fail(e));
    return () => {
      alive = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [step, challenge]);

  function goPassword(message: string | null) {
    setStep("password");
    setChallenge("");
    setCode("");
    setUseRecovery(false);
    setSetup(null);
    setError(message);
  }

  function fail(e: unknown) {
    if (e instanceof ApiError && e.status === 401 && e.message === CHALLENGE_EXPIRED) {
      goPassword(e.message);
    } else {
      setError(errorMessage(e));
    }
  }

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (e) {
      fail(e);
    } finally {
      setBusy(false);
    }
  }

  function submitBootstrap(e: FormEvent) {
    e.preventDefault();
    if (password !== password2) {
      setError("Les mots de passe ne correspondent pas.");
      return;
    }
    void run(async () => {
      await createAccount(username, password);
      setPassword2("");
      setStep("password");
    });
  }

  function submitPassword(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      const r = await loginPassword(username, password);
      setPassword("");
      setChallenge(r.challenge);
      setCode("");
      setStep(r.step === "totp_setup" ? "setup" : "totp");
    });
  }

  function submitTotp(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      await loginTotp(challenge, code.trim());
      onAuthenticated();
    });
  }

  function submitSetup(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      setRecoveryCodes(await totpConfirm(challenge, code.trim()));
      setSaved(false);
      setStep("recovery");
    });
  }

  // --- Serveur injoignable -------------------------------------------------
  if (status === null) {
    return (
      <Card subtitle="Serveur injoignable">
        <p className="mb-3 text-[13px] leading-snug text-ink-dim">
          Impossible de joindre le serveur NFOGen. Vérifiez qu'il est démarré, ou corrigez l'adresse de l'API.
        </p>
        <label htmlFor="login-base-url" className={LABEL}>
          URL de base de l'API
        </label>
        <input
          id="login-base-url"
          className={INPUT}
          value={baseUrl}
          onChange={(e) => setBaseUrlField(e.target.value)}
        />
        <Button
          variant="primary"
          className="mt-4 w-full"
          onClick={() => {
            setBaseUrl(baseUrl.trim());
            onAuthenticated();
          }}
        >
          Réessayer
        </Button>
      </Card>
    );
  }

  // --- Aucun compte utilisable --------------------------------------------
  if (!status.accountsLoginEnabled && !status.accountsBootstrapAvailable) {
    return (
      <Card subtitle="Connexion">
        <p className="mb-2 text-sm font-semibold text-ink">
          Aucune connexion web possible sans NFOGEN_ACCOUNTS_FILE
        </p>
        <p className="text-[13px] leading-snug text-ink-dim">
          Définissez NFOGEN_ACCOUNTS_FILE puis créez un compte avec la commande{" "}
          <code className="font-mono text-accent">nfogen accounts create</code>.
        </p>
      </Card>
    );
  }

  // Fichier de comptes defini, token defini (pas d'amorcage), mais aucun compte.
  if (!status.accountsExist && !status.accountsBootstrapAvailable) {
    return (
      <Card subtitle="Connexion">
        <p className="mb-2 text-sm font-semibold text-ink">Aucun compte n'existe encore</p>
        <p className="text-[13px] leading-snug text-ink-dim">
          Créez le premier compte sur le serveur avec la commande{" "}
          <code className="font-mono text-accent">nfogen accounts create &lt;identifiant&gt;</code>{" "}
          (à lancer sous l'utilisateur du service, voir le README), puis rechargez cette page.
        </p>
      </Card>
    );
  }

  // --- Etapes ---------------------------------------------------------------
  if (step === "bootstrap") {
    return (
      <Card subtitle="Première utilisation">
        <h1 className="mb-1 font-display text-base font-semibold">Créer le premier compte</h1>
        <p className="mb-2 text-[13px] leading-snug text-ink-dim">
          Aucun compte n'existe encore. Il sera protégé par une double authentification à la première connexion.
        </p>
        <form onSubmit={submitBootstrap}>
          <label htmlFor="login-user" className={LABEL}>Identifiant</label>
          <input id="login-user" className={INPUT} autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
          <label htmlFor="login-pass" className={LABEL}>Mot de passe</label>
          <input id="login-pass" type="password" className={INPUT} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          <label htmlFor="login-pass2" className={LABEL}>Confirmer le mot de passe</label>
          <input id="login-pass2" type="password" className={INPUT} autoComplete="new-password" value={password2} onChange={(e) => setPassword2(e.target.value)} required />
          <ErrorLine message={error} />
          <Button type="submit" variant="primary" className="mt-4 w-full" disabled={busy}>Créer le compte</Button>
        </form>
      </Card>
    );
  }

  if (step === "password") {
    return (
      <Card subtitle="Connexion">
        <form onSubmit={submitPassword}>
          <label htmlFor="login-user" className={LABEL}>Identifiant</label>
          <input id="login-user" className={INPUT} autoComplete="username" value={username} onChange={(e) => setUsername(e.target.value)} required />
          <label htmlFor="login-pass" className={LABEL}>Mot de passe</label>
          <input id="login-pass" type="password" className={INPUT} autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
          <ErrorLine message={error} />
          <Button type="submit" variant="primary" className="mt-4 w-full" disabled={busy}>Continuer</Button>
        </form>
      </Card>
    );
  }

  if (step === "totp") {
    return (
      <Card subtitle={`${username} · étape 2 sur 2`}>
        <form onSubmit={submitTotp}>
          {useRecovery ? (
            <>
              <h1 className="mb-1 font-display text-base font-semibold">Code de secours</h1>
              <p className="mb-2 text-[13px] leading-snug text-ink-dim">
                Saisissez l'un de vos codes de secours (usage unique).
              </p>
              <label htmlFor="login-recovery" className={LABEL}>Code de secours</label>
              <input id="login-recovery" className={`${INPUT} font-mono`} autoComplete="off" autoFocus value={code} onChange={(e) => setCode(e.target.value)} />
            </>
          ) : (
            <>
              <h1 className="mb-1 font-display text-base font-semibold">Code de vérification</h1>
              <p className="mb-2 text-[13px] leading-snug text-ink-dim">
                Saisissez le code à 6 chiffres affiché par votre appli d'authentification.
              </p>
              <label htmlFor="login-code" className="sr-only">Code de vérification</label>
              <input id="login-code" className={CODE_INPUT} inputMode="numeric" autoComplete="one-time-code" autoFocus value={code} onChange={(e) => setCode(digitsOnly(e.target.value))} />
            </>
          )}
          <ErrorLine message={error} />
          <Button type="submit" variant="primary" className="mt-4 w-full" disabled={busy || !code.trim()}>Se connecter</Button>
        </form>
        <Button
          variant="link"
          className="mt-3 block w-full text-center text-[13px]"
          onClick={() => {
            setUseRecovery(!useRecovery);
            setCode("");
            setError(null);
          }}
        >
          {useRecovery ? "Utiliser le code de l'appli" : "Utiliser un code de secours"}
        </Button>
        <Button variant="link-muted" className="mt-2 block w-full text-center text-[13px]" onClick={() => goPassword(null)}>
          ← Changer de compte
        </Button>
      </Card>
    );
  }

  if (step === "setup") {
    return (
      <Card subtitle={`${username} · activer la double authentification`}>
        <p className="mb-3 text-[13px] leading-snug text-ink-dim">
          Scannez ce QR code avec votre appli (Aegis, Google Authenticator, 2FAS…), puis saisissez le premier code.
        </p>
        <p className="mb-3 text-xs leading-snug text-ink-faint">
          Si vous recommencez, supprimez d'abord l'entrée déjà scannée dans votre application.
        </p>
        {setup ? (
          <>
            <img src={setup.qrDataUri} alt="QR code à scanner" className="mx-auto mb-2.5 h-36 w-36 rounded-lg bg-white p-2" />
            <div className="rounded-md border border-dashed border-line-strong bg-surface-2 p-2 text-center font-mono text-xs text-accent-ink">
              {chunk4(setup.secret)}
            </div>
          </>
        ) : (
          !error && <p className="text-[13px] text-ink-faint">Génération du QR code…</p>
        )}
        <form onSubmit={submitSetup}>
          <label htmlFor="login-first-code" className={LABEL}>Premier code</label>
          <input id="login-first-code" className={CODE_INPUT} inputMode="numeric" autoComplete="one-time-code" autoFocus value={code} onChange={(e) => setCode(digitsOnly(e.target.value))} />
          <ErrorLine message={error} />
          <Button type="submit" variant="primary" className="mt-4 w-full" disabled={busy || !setup || !code.trim()}>Activer</Button>
        </form>
        <Button variant="link-muted" className="mt-3 block w-full text-center text-[13px]" onClick={() => goPassword(null)}>
          ← Changer de compte
        </Button>
      </Card>
    );
  }

  // recovery
  return (
    <Card subtitle={`${username} · codes de secours`}>
      <p className="mb-2.5 rounded-md bg-warn-bg px-2.5 py-2 text-[13px] text-warn">
        Affichés une seule fois. Chacun ne sert qu'une fois, si vous perdez votre téléphone.
      </p>
      <RecoveryCodes codes={recoveryCodes} />
      <ErrorLine message={error} />
      <label className="mt-3 flex items-center gap-2 text-[13px] text-ink-dim">
        <input type="checkbox" checked={saved} onChange={(e) => setSaved(e.target.checked)} />
        Je les ai mis de côté
      </label>
      <Button variant="primary" className="mt-4 w-full" disabled={!saved} onClick={onAuthenticated}>
        Entrer dans NFOGen.nfo
      </Button>
    </Card>
  );
}
