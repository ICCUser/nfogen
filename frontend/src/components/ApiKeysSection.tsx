import { useEffect, useState } from "react";
import { createApiKey, listApiKeys, revokeApiKey } from "../api/client";
import type { ApiKeysState } from "../api/client";
import { ApiError } from "../api/types";
import Button from "./Button";
import ConfirmButton from "./ConfirmButton";

type Pending = { kind: "create"; name: string } | { kind: "revoke"; id: string; name: string };

function formatDate(iso: string): string {
  return new Date(iso).toLocaleString("fr-FR");
}

/** Cles API nommees (acces complet) : liste, creation et revocation, chaque
 * action sensible exigeant un code TOTP frais. Le secret n'est affiche qu'une
 * fois, a la creation. */
export default function ApiKeysSection({ currentUser }: { currentUser: string | null }) {
  const [state, setState] = useState<ApiKeysState | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [pending, setPending] = useState<Pending | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [codeError, setCodeError] = useState<string | null>(null);
  const [secret, setSecret] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [copyError, setCopyError] = useState<string | null>(null);

  function refresh(): Promise<void> {
    return listApiKeys()
      .then((s) => {
        setState(s);
        setError(null);
      })
      .catch((e) => setError(e instanceof ApiError ? e.message : "Chargement des clés impossible."));
  }

  useEffect(() => {
    void refresh();
  }, []);

  function openPending(action: Pending) {
    setPending(action);
    setCode("");
    setCodeError(null);
    if (action.kind === "create") {
      setSecret(null);
      setCopied(false);
      setCopyError(null);
    }
  }

  async function handleVerified() {
    if (!pending) return;
    setBusy(true);
    setCodeError(null);
    try {
      if (pending.kind === "create") {
        const created = await createApiKey(pending.name, code.trim());
        setSecret(created.secret);
        setCopied(false);
        setCopyError(null);
        setNewName("");
      } else {
        await revokeApiKey(pending.id, code.trim());
      }
      setPending(null);
      await refresh();
    } catch (e) {
      setCodeError(
        e instanceof ApiError && e.status === 403
          ? "Code refusé : attendez le code suivant de votre application (un code ne sert qu'une fois)."
          : e instanceof ApiError
            ? e.message
            : "Erreur inattendue.",
      );
    } finally {
      setBusy(false);
    }
  }

  async function copySecret() {
    if (!secret) return;
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
      setCopyError(null);
    } catch {
      setCopyError("Copie impossible : sélectionnez la clé et copiez-la à la main.");
    }
  }

  return (
    <div className="max-w-md space-y-3 border-t border-line pt-4 lg:border-t-0 lg:pt-0">
      <h2 className="font-display text-lg font-semibold text-ink">Clés API</h2>
      <p className="text-sm text-ink-dim">
        Une clé nommée donne un accès complet à l'API de NFOGen.nfo, par exemple pour Radarr ou
        Sonarr. Chaque clé se révoque seule, sans toucher aux autres.
      </p>

      {error && <p role="alert" className="text-sm text-crit">{error}</p>}

      {state && !state.configured && (
        <p className="rounded-md bg-warn-bg px-2.5 py-2 text-[13px] text-warn">
          Les clés API ne sont pas configurées sur ce serveur. Définissez NFOGEN_API_KEYS_FILE
          (ou NFOGEN_ACCOUNTS_FILE) puis redémarrez le service.
        </p>
      )}

      {state?.envToken && (
        <p className="text-sm text-ink-dim">
          Le jeton défini par NFOGEN_API_TOKEN reste actif : il est non révocable depuis cette page.
        </p>
      )}

      {state?.configured && (
        <>
          {state.keys.length === 0 ? (
            <p className="text-sm text-ink-faint">Aucune clé pour le moment.</p>
          ) : (
            <ul className="divide-y divide-line rounded-md border border-line bg-surface">
              {state.keys.map((k) => (
                <li key={k.id} className="space-y-1 px-3 py-2 text-sm">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="flex items-center gap-2">
                      <span className="font-medium text-ink">{k.name}</span>
                      <span className="font-mono text-xs text-ink-faint">{k.prefix}…</span>
                    </span>
                    <ConfirmButton
                      variant="link-danger"
                      size="sm"
                      question={`Révoquer « ${k.name} » ? Les applications qui l'utilisent perdent l'accès immédiatement.`}
                      confirmLabel="Oui, révoquer"
                      onConfirm={() => openPending({ kind: "revoke", id: k.id, name: k.name })}
                    >
                      Révoquer
                    </ConfirmButton>
                  </div>
                  <p className="text-xs text-ink-faint">
                    Créée le {formatDate(k.createdAt)} par {k.createdBy}
                    {k.createdBy === currentUser ? " (vous)" : ""} · Dernière utilisation :{" "}
                    {k.lastUsedAt ? formatDate(k.lastUsedAt) : "jamais"}
                  </p>
                </li>
              ))}
            </ul>
          )}

          <div className="flex items-end gap-2">
            <label className="block text-sm font-medium text-ink-dim">
              Nom de la clé
              <input
                className="mt-1 rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink"
                maxLength={64}
                value={newName}
                onChange={(e) => setNewName(e.target.value)}
              />
            </label>
            <Button
              variant="primary"
              disabled={!newName.trim()}
              onClick={() => openPending({ kind: "create", name: newName.trim() })}
            >
              Créer
            </Button>
          </div>
        </>
      )}

      {pending && (
        <div className="space-y-2 rounded-md border border-line bg-surface-2 p-3">
          <p className="text-sm text-ink-dim">
            {pending.kind === "create"
              ? `Création de la clé « ${pending.name} ».`
              : `Révocation de la clé « ${pending.name} ».`}
          </p>
          <label className="block text-sm font-medium text-ink-dim">
            Code de vérification
            <input
              className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 font-mono text-sm text-ink"
              inputMode="numeric"
              autoComplete="one-time-code"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, ""))}
            />
          </label>
          <p className="text-xs text-ink-faint">Code à 6 chiffres de votre application d'authentification.</p>
          {codeError && <p role="alert" className="text-sm text-crit">{codeError}</p>}
          <div className="flex gap-2">
            <Button variant="primary" size="sm" disabled={busy || !code.trim()} onClick={() => void handleVerified()}>
              Confirmer
            </Button>
            <Button size="sm" onClick={() => setPending(null)}>Annuler</Button>
          </div>
        </div>
      )}

      {secret && (
        <div className="space-y-2">
          <p className="rounded-md bg-warn-bg px-2.5 py-2 text-[13px] text-warn">
            Copiez cette clé maintenant : elle ne sera plus affichée.
          </p>
          <p className="break-all rounded-md bg-surface-2 p-2.5 font-mono text-[13px] text-ink">{secret}</p>
          <div className="flex gap-2">
            <Button size="sm" onClick={() => void copySecret()}>{copied ? "Copié" : "Copier"}</Button>
            <Button size="sm" onClick={() => setSecret(null)}>Fermer</Button>
          </div>
          {copyError && (
            <p role="alert" className="rounded-md bg-crit-bg px-2.5 py-2 text-[13px] text-crit">{copyError}</p>
          )}
        </div>
      )}
    </div>
  );
}
