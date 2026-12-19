import { ChevronDown } from "lucide-react";
import { useEffect, useState } from "react";
import {
  createAccount,
  deleteAccount,
  gapscanConfig,
  gapscanConfigWrite,
  listAccounts,
  regenerateRecoveryCodes,
  resetTotp,
  UNAUTHORIZED_EVENT,
} from "../api/client";
import { getAuthStatus, getBaseUrl, logout, setBaseUrl } from "../api/settings";
import { ApiError } from "../api/types";
import type { GapscanConfig, GapscanConfigWrite } from "../api/types";
import { KeyValueEditor } from "../components/ListEditor";
import { useProfile } from "../useProfile";
import Button from "../components/Button";
import ConfirmButton from "../components/ConfirmButton";
import AppearancePicker from "../components/AppearancePicker";
import RecoveryCodes from "../components/RecoveryCodes";
import ApiKeysSection from "../components/ApiKeysSection";

export default function SettingsPage() {
  const [baseUrl, setBaseUrlState] = useState(getBaseUrl());
  const [baseUrlSaved, setBaseUrlSaved] = useState(false);

  // Configuration GLOBALE (Sonarr/Radarr/qBittorrent/TMDB/mise en scene/
  // mappings de chemins) : migree depuis LibraryPage (independante du profil de tracker actif, pas sa place
  // sur la page Bibliotheque). Repliee par defaut, depliee automatiquement
  // si ni Sonarr ni Radarr ne sont configures (voir l'effet plus bas).
  const { profile } = useProfile();
  const [gConfig, setGConfig] = useState<GapscanConfig | null>(null);
  const [showGlobalConfigForm, setShowGlobalConfigForm] = useState(false);
  const [globalConfigSaving, setGlobalConfigSaving] = useState(false);
  const [globalConfigSaved, setGlobalConfigSaved] = useState(false);
  const [globalConfigError, setGlobalConfigError] = useState<string | null>(null);
  const [sonarrUrl, setSonarrUrl] = useState("");
  const [sonarrApiKey, setSonarrApiKey] = useState("");
  const [radarrUrl, setRadarrUrl] = useState("");
  const [radarrApiKey, setRadarrApiKey] = useState("");
  const [sonarrPathMappings, setSonarrPathMappings] = useState<Record<string, string>>({});
  const [radarrPathMappings, setRadarrPathMappings] = useState<Record<string, string>>({});
  const [stagingDir, setStagingDir] = useState("");
  const [qbittorrentUrl, setQbittorrentUrl] = useState("");
  const [qbittorrentUsername, setQbittorrentUsername] = useState("");
  const [qbittorrentPassword, setQbittorrentPassword] = useState("");
  const [qbittorrentVerifySsl, setQbittorrentVerifySsl] = useState(true);
  const [autoSeed, setAutoSeed] = useState(false);
  const [tmdbApiKey, setTmdbApiKey] = useState("");

  useEffect(() => {
    gapscanConfig(profile)
      .catch(() => null)
      .then((c) => {
        if (!c) return;
        setGConfig(c);
        setSonarrUrl(c.sonarr_url ?? "");
        setRadarrUrl(c.radarr_url ?? "");
        setSonarrPathMappings(c.sonarr_path_mappings);
        setRadarrPathMappings(c.radarr_path_mappings);
        setStagingDir(c.staging_dir ?? "");
        setQbittorrentUrl(c.qbittorrent_url ?? "");
        setQbittorrentVerifySsl(c.qbittorrent_verify_ssl ?? true);
        setAutoSeed(c.auto_seed ?? false);
        if (!c.sonarr_configured && !c.radarr_configured) setShowGlobalConfigForm(true);
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile]);

  async function handleSaveGlobalConfig() {
    setGlobalConfigSaving(true);
    setGlobalConfigError(null);
    setGlobalConfigSaved(false);
    try {
      // Seuls les champs non vides sont envoyes : un champ cle laisse vide
      // ne doit pas effacer une valeur deja enregistree (PUT partiel cote
      // serveur, voir gapscan_config_store.write()).
      const fields: GapscanConfigWrite = {};
      if (sonarrUrl.trim()) fields.sonarr_url = sonarrUrl.trim();
      if (sonarrApiKey.trim()) fields.sonarr_api_key = sonarrApiKey.trim();
      if (radarrUrl.trim()) fields.radarr_url = radarrUrl.trim();
      if (radarrApiKey.trim()) fields.radarr_api_key = radarrApiKey.trim();
      if (stagingDir.trim()) fields.staging_dir = stagingDir.trim();
      if (qbittorrentUrl.trim()) fields.qbittorrent_url = qbittorrentUrl.trim();
      if (qbittorrentUsername.trim()) fields.qbittorrent_username = qbittorrentUsername.trim();
      if (qbittorrentPassword.trim()) fields.qbittorrent_password = qbittorrentPassword.trim();
      if (tmdbApiKey.trim()) fields.tmdb_api_key = tmdbApiKey.trim();
      // Contrairement aux champs texte ci-dessus, une case a cocher
      // represente toujours une valeur explicite (pas d'etat "vide") --
      // toujours envoyee.
      fields.qbittorrent_verify_ssl = qbittorrentVerifySsl;
      fields.auto_seed = autoSeed;
      // Contrairement aux cles/URLs ci-dessus, un dictionnaire vide est une
      // valeur explicite valide ("aucun mapping") : toujours envoye.
      fields.sonarr_path_mappings = sonarrPathMappings;
      fields.radarr_path_mappings = radarrPathMappings;

      const updated = await gapscanConfigWrite(fields, profile);
      setGConfig(updated);
      setSonarrApiKey("");
      setRadarrApiKey("");
      setQbittorrentPassword("");
      setTmdbApiKey("");
      setGlobalConfigSaved(true);
    } catch (e) {
      setGlobalConfigError(e instanceof ApiError ? e.message : "Enregistrement impossible.");
    } finally {
      setGlobalConfigSaving(false);
    }
  }

  const [accountsLoginEnabled, setAccountsLoginEnabled] = useState(false);
  const [authRequired, setAuthRequired] = useState(false);
  const [authenticated, setAuthenticated] = useState(true);

  const [busy, setBusy] = useState(false);

  const [currentUser, setCurrentUser] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<{ username: string; totpEnabled: boolean }[] | null>(null);
  // Action sensible en attente d'un code de verification TOTP frais.
  const [pending, setPending] = useState<{ kind: "reset"; username: string } | { kind: "regen" } | null>(null);
  const [verifyCode, setVerifyCode] = useState("");
  const [verifyBusy, setVerifyBusy] = useState(false);
  const [verifyError, setVerifyError] = useState<string | null>(null);
  const [regeneratedCodes, setRegeneratedCodes] = useState<string[] | null>(null);
  const [accountsError, setAccountsError] = useState<string | null>(null);
  const [newAccountUsername, setNewAccountUsername] = useState("");
  const [newAccountPassword, setNewAccountPassword] = useState("");

  function refreshAuthStatus() {
    getAuthStatus()
      .then((status) => {
        setAuthRequired(status.authRequired);
        setAuthenticated(status.authenticated);
        setAccountsLoginEnabled(status.accountsLoginEnabled);
        setCurrentUser(status.username);
      })
      .catch(() => {
        // API injoignable : ne bloque pas l'affichage de la page, le reste
        // de l'interface remontera l'erreur reseau au bon endroit.
      });
  }

  function refreshAccounts() {
    setAccountsError(null);
    listAccounts()
      .then((list) => setAccounts(list))
      .catch((e) => {
        setAccounts(null);
        setAccountsError(e instanceof ApiError ? e.message : "Comptes indisponibles.");
      });
  }

  useEffect(refreshAuthStatus, []);
  useEffect(() => {
    if (authenticated && accountsLoginEnabled) refreshAccounts();
  }, [authenticated, accountsLoginEnabled]);

  function saveBaseUrl() {
    setBaseUrl(baseUrl.trim());
    setBaseUrlSaved(true);
    refreshAuthStatus();
  }

  async function handleAddAccount() {
    setAccountsError(null);
    try {
      await createAccount(newAccountUsername.trim(), newAccountPassword);
      setNewAccountUsername("");
      setNewAccountPassword("");
      refreshAccounts();
    } catch (e) {
      setAccountsError(e instanceof ApiError ? e.message : "Erreur inattendue.");
    }
  }

  async function handleDeleteAccount(name: string) {
    // Confirme en amont par le ConfirmButton "Supprimer" de la ligne (audit
    // front 2026-10-14, lot 4 : plus de window.confirm()).
    setAccountsError(null);
    try {
      await deleteAccount(name);
      refreshAccounts();
    } catch (e) {
      setAccountsError(e instanceof ApiError ? e.message : "Erreur inattendue.");
    }
  }

  function openPending(action: NonNullable<typeof pending>) {
    setPending(action);
    setVerifyCode("");
    setVerifyError(null);
    setRegeneratedCodes(null);
  }

  async function handleVerified() {
    if (!pending) return;
    setVerifyBusy(true);
    setVerifyError(null);
    try {
      if (pending.kind === "reset") {
        await resetTotp(pending.username, verifyCode.trim());
        setPending(null);
        refreshAccounts();
      } else {
        setRegeneratedCodes(await regenerateRecoveryCodes(verifyCode.trim()));
        setPending(null);
      }
    } catch (e) {
      setVerifyError(
        e instanceof ApiError && e.status === 403
          ? "Code refusé : attendez le code suivant de votre application (un code ne sert qu'une fois)."
          : e instanceof ApiError
            ? e.message
            : "Erreur inattendue.",
      );
    } finally {
      setVerifyBusy(false);
    }
  }

  async function handleLogout() {
    setBusy(true);
    try {
      await logout();
    } finally {
      // Prevenir App : elle recharge le statut et ramene a l'ecran de connexion.
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
      refreshAuthStatus();
      setBusy(false);
    }
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-2">
      <div className="space-y-6">
      <div className="max-w-md space-y-3">
        <h1 className="font-display text-xl font-semibold text-ink">Apparence</h1>
        <AppearancePicker />
      </div>

      <div className="max-w-md space-y-4 border-t border-line pt-4">
        <h2 className="font-display text-lg font-semibold text-ink">Réglages de connexion</h2>
        <label className="block text-sm font-medium text-ink-dim">
          URL de base de l'API
          <input
            className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
            value={baseUrl}
            onChange={(e) => {
              setBaseUrlState(e.target.value);
              setBaseUrlSaved(false);
            }}
            placeholder="(même origine, vide par défaut)"
          />
        </label>
        <Button
          variant="primary"
          onClick={saveBaseUrl}
        >
          Enregistrer
        </Button>
        <span role="status" className="ml-3 text-sm text-good">
          {baseUrlSaved ? "Enregistré." : ""}
        </span>
      </div>

      <div className="max-w-md space-y-3 border-t border-line pt-4">
        <h2 className="font-display text-lg font-semibold text-ink">Authentification</h2>

        {!authRequired && (
          <p className="text-sm text-ink-dim">
            Cette API n'a pas été démarrée avec{" "}
            <code className="rounded bg-surface-2 px-1 font-mono">NFOGEN_API_TOKEN</code> ni{" "}
            <code className="rounded bg-surface-2 px-1 font-mono">NFOGEN_ACCOUNTS_FILE</code> : aucune
            connexion n'est nécessaire.
          </p>
        )}

        {authRequired && authenticated && (
          <div className="space-y-2">
            <p className="text-sm text-good">Connecté.</p>
            <Button
              variant="secondary"
              disabled={busy}
              onClick={handleLogout}
            >
              Se déconnecter
            </Button>
          </div>
        )}

      </div>
      </div>

      <div className="space-y-6">
      {authenticated && accountsLoginEnabled && (
        <div className="max-w-md space-y-3 border-t border-line pt-4 lg:border-t-0 lg:pt-0">
          <h2 className="font-display text-lg font-semibold text-ink">Comptes administrateurs</h2>
          <p className="text-sm text-ink-dim">
            Tous les comptes ont les mêmes droits — l'intérêt est de pouvoir révoquer un accès
            précis sans toucher aux autres.
          </p>

          {accountsError && <p className="text-sm text-crit">{accountsError}</p>}

          {accounts && (
            <ul className="divide-y divide-line rounded-md border border-line bg-surface">
              {accounts.map(({ username: name, totpEnabled }) => (
                <li key={name} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-sm">
                  <span className="flex items-center gap-2">
                    <span className="font-mono text-ink">{name}</span>
                    {name === currentUser && <span className="text-xs text-ink-faint">(vous)</span>}
                    <span
                      className={`rounded px-1.5 py-0.5 text-xs ${totpEnabled ? "bg-good-bg text-good" : "bg-warn-bg text-warn"}`}
                    >
                      {totpEnabled ? "TOTP actif" : "TOTP à activer"}
                    </span>
                  </span>
                  <span className="flex items-center gap-3">
                    <Button
                      variant="link"
                      size="sm"
                      aria-label={`Réinitialiser le TOTP de ${name}`}
                      onClick={() => openPending({ kind: "reset", username: name })}
                    >
                      Réinitialiser le TOTP
                    </Button>
                    <ConfirmButton
                      variant="link-danger"
                      size="sm"
                      question={`Supprimer « ${name} » ? Ses sessions actives sont révoquées immédiatement.`}
                      confirmLabel="Oui, supprimer"
                      onConfirm={() => handleDeleteAccount(name)}
                    >
                      Supprimer
                    </ConfirmButton>
                  </span>
                </li>
              ))}
            </ul>
          )}

          {currentUser && (
            <Button variant="secondary" size="sm" onClick={() => openPending({ kind: "regen" })}>
              Régénérer mes codes de secours
            </Button>
          )}

          {pending && (
            <div className="space-y-2 rounded-md border border-line bg-surface-2 p-3">
              <p className="text-sm text-ink-dim">
                {pending.kind === "reset"
                  ? `Le compte « ${pending.username} » devra réenrôler son application d'authentification et recevra de nouveaux codes de secours.`
                  : "Les codes de secours actuels seront remplacés par de nouveaux."}
              </p>
              {pending.kind === "reset" && pending.username === currentUser && (
                <p className="text-sm text-warn">
                  Vous serez déconnecté immédiatement et devrez vous reconnecter.
                </p>
              )}
              <label className="block text-sm font-medium text-ink-dim">
                Code de vérification
                <input
                  className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 font-mono text-sm text-ink"
                  inputMode="numeric"
                  autoComplete="one-time-code"
                  value={verifyCode}
                  onChange={(e) => setVerifyCode(e.target.value)}
                />
              </label>
              <p className="text-xs text-ink-faint">Code à 6 chiffres de votre application d'authentification.</p>
              {verifyError && <p role="alert" className="text-sm text-crit">{verifyError}</p>}
              <div className="flex gap-2">
                <Button variant="primary" size="sm" disabled={verifyBusy || !verifyCode.trim()} onClick={handleVerified}>
                  Confirmer
                </Button>
                <Button size="sm" onClick={() => setPending(null)}>Annuler</Button>
              </div>
            </div>
          )}

          {regeneratedCodes && (
            <div className="space-y-2">
              <p className="rounded-md bg-warn-bg px-2.5 py-2 text-[13px] text-warn">
                Affichés une seule fois. Chacun ne sert qu'une fois, si vous perdez votre téléphone.
              </p>
              <RecoveryCodes codes={regeneratedCodes} />
              <Button size="sm" onClick={() => setRegeneratedCodes(null)}>Fermer</Button>
            </div>
          )}

          <div className="flex items-end gap-2">
            <label className="block text-sm font-medium text-ink-dim">
              Identifiant
              <input
                className="mt-1 rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink"
                value={newAccountUsername}
                onChange={(e) => setNewAccountUsername(e.target.value)}
              />
            </label>
            <label className="block text-sm font-medium text-ink-dim">
              Mot de passe
              <input
                className="mt-1 rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink"
                type="password"
                value={newAccountPassword}
                onChange={(e) => setNewAccountPassword(e.target.value)}
              />
            </label>
            <Button
              variant="primary"
              disabled={!newAccountUsername.trim() || !newAccountPassword}
              onClick={handleAddAccount}
            >
              Ajouter
            </Button>
          </div>
        </div>
      )}

      {authenticated && accountsLoginEnabled && <ApiKeysSection currentUser={currentUser} />}

      <div className="space-y-3 border-t border-line pt-4">
        <div className="rounded-md border border-line bg-surface">
          <button
            type="button"
            onClick={() => setShowGlobalConfigForm((v) => !v)}
            aria-expanded={showGlobalConfigForm}
            className="flex w-full items-center justify-between px-4 py-3 text-left text-sm font-medium text-ink transition-colors duration-100 hover:bg-surface-2 active:bg-line"
          >
            Configuration globale (Sonarr, Radarr, qBittorrent, TMDB)
            <ChevronDown
              size={16}
              aria-hidden="true"
              className={`text-ink-faint transition-transform duration-200 motion-reduce:transition-none ${showGlobalConfigForm ? "rotate-180" : ""}`}
            />
          </button>
          {showGlobalConfigForm && (
            // Toute modification d'un champ efface "Enregistré." (l'evenement
            // change des champs remonte jusqu'ici).
            <div className="space-y-3 border-t border-line p-4" onChange={() => setGlobalConfigSaved(false)}>
              <p className="text-xs text-ink-faint">
                Commune à tous les profils — indépendante du profil de tracker actif. Enregistré
                côté serveur, dans la base de données de nfogen (aucune variable
                d'environnement requise). Un champ « clé »/« mot de passe » laissé vide ne modifie pas la valeur
                déjà enregistrée.
              </p>

              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                <label className="block text-sm font-medium text-ink-dim">
                  URL Sonarr
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    placeholder="http://sonarr.local:8989"
                    value={sonarrUrl}
                    onChange={(e) => setSonarrUrl(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  Clé API Sonarr
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    type="password"
                    placeholder={gConfig?.sonarr_configured ? "•••• (enregistrée)" : ""}
                    value={sonarrApiKey}
                    onChange={(e) => setSonarrApiKey(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  URL Radarr
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    placeholder="http://radarr.local:7878"
                    value={radarrUrl}
                    onChange={(e) => setRadarrUrl(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  Clé API Radarr
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    type="password"
                    placeholder={gConfig?.radarr_configured ? "•••• (enregistrée)" : ""}
                    value={radarrApiKey}
                    onChange={(e) => setRadarrApiKey(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  Dossier de mise en scène
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    placeholder="/data/staging"
                    value={stagingDir}
                    onChange={(e) => setStagingDir(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  URL qBittorrent
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    placeholder="http://qbittorrent.local:8080"
                    value={qbittorrentUrl}
                    onChange={(e) => setQbittorrentUrl(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  Utilisateur qBittorrent
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    value={qbittorrentUsername}
                    onChange={(e) => setQbittorrentUsername(e.target.value)}
                  />
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  Mot de passe qBittorrent
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    type="password"
                    placeholder={gConfig?.qbittorrent_configured ? "•••• (enregistré)" : ""}
                    value={qbittorrentPassword}
                    onChange={(e) => setQbittorrentPassword(e.target.value)}
                  />
                </label>
                <label className="flex items-center gap-2 text-sm font-medium text-ink-dim">
                  <input
                    type="checkbox"
                    checked={qbittorrentVerifySsl}
                    onChange={(e) => setQbittorrentVerifySsl(e.target.checked)}
                  />
                  Vérifier le certificat SSL de qBittorrent
                </label>
                {!qbittorrentVerifySsl && (
                  <p className="text-xs text-ink-faint">
                    Désactivé : utile si le WebUI qBittorrent utilise un certificat auto-signé
                    (courant en HTTPS local) — la connexion reste chiffrée, seule la vérification
                    du certificat est ignorée.
                  </p>
                )}
                <label className="flex items-center gap-2 text-sm font-medium text-ink-dim">
                  <input type="checkbox" checked={autoSeed} onChange={(e) => setAutoSeed(e.target.checked)} />
                  Seeder automatiquement chaque titre dès sa mise en scène
                </label>
                <label className="block text-sm font-medium text-ink-dim">
                  Clé API TMDB
                  <input
                    className="mt-1 w-full rounded-md border border-line-strong bg-surface px-3 py-2 text-sm text-ink font-mono"
                    type="password"
                    placeholder={gConfig?.tmdb_configured ? "•••• (enregistrée)" : ""}
                    value={tmdbApiKey}
                    onChange={(e) => setTmdbApiKey(e.target.value)}
                  />
                </label>
              </div>

              <div className="space-y-2">
                <p className="text-sm font-medium text-ink-dim">
                  Mapping de chemins Sonarr (si nfogen ne voit pas les mêmes chemins que Sonarr)
                </p>
                <KeyValueEditor
                  value={sonarrPathMappings}
                  onChange={setSonarrPathMappings}
                  keyPlaceholder="Chemin distant (Sonarr)"
                  valuePlaceholder="Chemin local (nfogen)"
                />
              </div>
              <div className="space-y-2">
                <p className="text-sm font-medium text-ink-dim">
                  Mapping de chemins Radarr (si nfogen ne voit pas les mêmes chemins que Radarr)
                </p>
                <KeyValueEditor
                  value={radarrPathMappings}
                  onChange={setRadarrPathMappings}
                  keyPlaceholder="Chemin distant (Radarr)"
                  valuePlaceholder="Chemin local (nfogen)"
                />
              </div>

              {globalConfigError && <p role="alert" className="text-sm text-crit">{globalConfigError}</p>}

              <div className="flex items-center gap-3">
                <Button
                  variant="primary"
                  onClick={handleSaveGlobalConfig}
                  disabled={globalConfigSaving}
                >
                  {globalConfigSaving ? "Enregistrement…" : "Enregistrer"}
                </Button>
                {/* Region live toujours presente (annoncee par les lecteurs d'ecran
                    quand son texte change) ; le message reste jusqu'a la
                    prochaine modification -- plus de disparition apres 2 s
                    (audit front 2026-10-14, lot 4). */}
                <span role="status" className="text-sm text-good">
                  {globalConfigSaved ? "Enregistré." : ""}
                </span>
              </div>
            </div>
          )}
        </div>
      </div>
      </div>
    </div>
  );
}
