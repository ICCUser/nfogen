import { getBaseUrl } from "./settings";
import type {
  CommitJob,
  GapscanConfig,
  GapscanConfigWrite,
  GapscanResultsPage,
  GapscanStatus,
  LibraryStatus,
  GenerateResult,
  IntegrityJob,
  LibraryResultsPage,
  ManagedProfile,
  ConformityState,
  MediainfoScanStatus,
  MediainfoState,
  NameProposal,
  ProfilesByCategory,
  RulesDocument,
  SeasonPackRequest,
  SeedingTorrent,
  SeedMatchJob,
  StagedOverview,
  SendToTrackerResult,
  TasksResponse,
  DashboardResponse,
  UploadReadyCounts,
  TemplatesDocument,
  UploadPrepFile,
  UploadPreviewJob,
} from "./types";
import { ApiError } from "./types";

/** Enveloppe fetch() pour transformer un echec reseau (connexion perdue en
 * cours d'envoi, serveur injoignable...) en ApiError, comme une reponse HTTP
 * classique. Sans ca, ces echecs remontent comme une exception generique et
 * l'UI affiche un message inexploitable ("Erreur inattendue"). */
async function safeFetch(url: string, init: RequestInit): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch {
    throw new ApiError(
      0,
      "Connexion perdue avec le serveur (reseau interrompu, fichier trop volumineux, ou serveur indisponible).",
    );
  }
}

/** Evenement emis sur toute reponse 401 : l'application bascule alors sur
 * l'ecran de connexion (session expiree ou revoquee). */
export const UNAUTHORIZED_EVENT = "nfogen:unauthorized";

export async function request<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !(init.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  // credentials: "include" -- l'authentification se fait via le cookie de
  // session httpOnly pose par POST /login (nfogen/api.py), jamais via un
  // en-tete construit ici : ce module n'a plus jamais acces au token.
  const resp = await safeFetch(`${getBaseUrl()}${path}`, { ...init, headers, credentials: "include" });
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      detail = body.detail ?? detail;
    } catch {
      // pas de corps JSON (ex. erreur reseau côté proxy) : on garde statusText
    }
    if (resp.status === 401) window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    throw new ApiError(resp.status, detail);
  }
  if (resp.status === 204) return undefined as T;
  const contentType = resp.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    return (await resp.json()) as T;
  }
  return (await resp.text()) as unknown as T;
}

// --------------------------------------------------------------------------- //
// Registre complet (tous profils, y compris C411 livre/lecture seule)
// --------------------------------------------------------------------------- //
export function listAllProfiles(): Promise<ProfilesByCategory> {
  return request<ProfilesByCategory>("/profiles");
}

// --------------------------------------------------------------------------- //
// Profils utilisateur geres dynamiquement (NFOGEN_PROFILES_DIR)
// --------------------------------------------------------------------------- //
export function listManagedProfiles(): Promise<string[]> {
  return request<string[]>("/profiles/store");
}

export function readManagedProfile(name: string): Promise<ManagedProfile> {
  return request<ManagedProfile>(`/profiles/store/${encodeURIComponent(name)}`);
}

export function writeManagedProfile(
  name: string,
  rules: RulesDocument,
  templates: TemplatesDocument,
): Promise<void> {
  return request(`/profiles/store/${encodeURIComponent(name)}`, {
    method: "PUT",
    body: JSON.stringify({ rules, templates }),
  });
}

export function deleteManagedProfile(name: string): Promise<void> {
  return request(`/profiles/store/${encodeURIComponent(name)}`, { method: "DELETE" });
}

export async function exportManagedProfile(name: string): Promise<Blob> {
  const resp = await safeFetch(`${getBaseUrl()}/profiles/store/${encodeURIComponent(name)}/export`, {
    credentials: "include",
  });
  if (!resp.ok) throw new ApiError(resp.status, resp.statusText);
  return resp.blob();
}

export function importManagedProfile(name: string, file: File): Promise<void> {
  const form = new FormData();
  form.append("file", file);
  return request(`/profiles/store/${encodeURIComponent(name)}/import`, {
    method: "POST",
    body: form,
  });
}

// --------------------------------------------------------------------------- //
// Comptes administrateurs nommes (NFOGEN_ACCOUNTS_FILE), alternative au
// token partage -- meme role unique, juste un acces individuel revocable.
// --------------------------------------------------------------------------- //
export interface AccountInfo {
  username: string;
  totpEnabled: boolean;
}

export async function listAccounts(): Promise<AccountInfo[]> {
  const rows = await request<{ username: string; totp_enabled: boolean }[]>("/accounts");
  return rows.map((r) => ({ username: r.username, totpEnabled: r.totp_enabled }));
}

/** Reinitialise le TOTP d'un compte (exige le code TOTP de l'appelant). */
export function resetTotp(username: string, code: string): Promise<void> {
  return request(`/accounts/${encodeURIComponent(username)}/reset-totp`, {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

/** Regenere les codes de secours du compte connecte (exige un code TOTP). */
export async function regenerateRecoveryCodes(code: string): Promise<string[]> {
  const body = await request<{ recovery_codes: string[] }>("/account/recovery-codes", {
    method: "POST",
    body: JSON.stringify({ code }),
  });
  return body.recovery_codes;
}

export function createAccount(username: string, password: string): Promise<void> {
  return request("/accounts", { method: "POST", body: JSON.stringify({ username, password }) });
}

export function deleteAccount(username: string): Promise<void> {
  return request(`/accounts/${encodeURIComponent(username)}`, { method: "DELETE" });
}

export interface ApiKeyInfo {
  id: string;
  name: string;
  prefix: string;
  createdAt: string;
  createdBy: string;
  lastUsedAt: string | null;
}

export interface ApiKeysState {
  configured: boolean;
  keys: ApiKeyInfo[];
  envToken: boolean;
}

interface ApiKeyRow {
  id: string;
  name: string;
  prefix: string;
  created_at: string;
  created_by: string;
  last_used_at: string | null;
}

function toApiKeyInfo(r: ApiKeyRow): ApiKeyInfo {
  return {
    id: r.id,
    name: r.name,
    prefix: r.prefix,
    createdAt: r.created_at,
    createdBy: r.created_by,
    lastUsedAt: r.last_used_at,
  };
}

/** Cles API nommees (routes reservees aux sessions de compte). */
export async function listApiKeys(): Promise<ApiKeysState> {
  const body = await request<{ configured: boolean; keys: ApiKeyRow[]; env_token: boolean }>("/api-keys");
  return { configured: body.configured, keys: body.keys.map(toApiKeyInfo), envToken: body.env_token };
}

/** Cree une cle (exige un code TOTP frais). Le secret n'est renvoye qu'ici. */
export async function createApiKey(name: string, code: string): Promise<{ key: ApiKeyInfo; secret: string }> {
  const body = await request<{ key: ApiKeyRow; secret: string }>("/api-keys", {
    method: "POST",
    body: JSON.stringify({ name, code }),
  });
  return { key: toApiKeyInfo(body.key), secret: body.secret };
}

/** Revoque une cle (exige un code TOTP frais). */
export function revokeApiKey(id: string, code: string): Promise<void> {
  return request(`/api-keys/${encodeURIComponent(id)}/revoke`, {
    method: "POST",
    body: JSON.stringify({ code }),
  });
}

// --------------------------------------------------------------------------- //
// Proposition de nom (noms de fichiers seuls, aucun upload)
// --------------------------------------------------------------------------- //
export function proposeReleaseName(opts: {
  profile: string;
  category: string;
  filenames: string[];
  titleHints?: (string | null)[];
}): Promise<NameProposal> {
  const { titleHints, ...rest } = opts;
  return request<NameProposal>("/propose-name", {
    method: "POST",
    body: JSON.stringify({ ...rest, title_hints: titleHints }),
  });
}

// --------------------------------------------------------------------------- //
// Generation (apercu live)
// --------------------------------------------------------------------------- //
export async function previewGenerate(
  profile: string,
  category: string,
  data: Record<string, unknown>,
): Promise<GenerateResult> {
  const resp = await safeFetch(`${getBaseUrl()}/generate/json`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify({ profile, category, data }),
  });
  const warnings = (resp.headers.get("X-Nfogen-Warnings") || "")
    .split(" | ")
    .filter(Boolean);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      detail = (await resp.json()).detail ?? detail;
    } catch {
      // ignore
    }
    throw new ApiError(resp.status, detail);
  }
  const nfo = await resp.text();
  return { nfo, warnings, filename: null };
}

/** Genere un NFO a partir de metadonnees deja extraites (POST
 * /generate/json), sans upload de fichier -- typiquement `data.raw_text` +
 * `data.video_metadata` extraits cote navigateur via WebAssembly (voir
 * `src/lib/clientMediaInfo.ts`). Demande `?download=1` pour recuperer aussi
 * le nom de fichier impose par le profil, comme `generateUpload`. */
export async function generateFromMetadata(opts: {
  profile: string;
  category: string;
  data: Record<string, unknown>;
}): Promise<GenerateResult> {
  const resp = await safeFetch(`${getBaseUrl()}/generate/json?download=1`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify(opts),
  });
  const warnings = (resp.headers.get("X-Nfogen-Warnings") || "").split(" | ").filter(Boolean);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      detail = (await resp.json()).detail ?? detail;
    } catch {
      // ignore
    }
    throw new ApiError(resp.status, detail);
  }
  const disposition = resp.headers.get("content-disposition") || "";
  const match = /filename="(.+?)"/.exec(disposition);
  const nfo = await resp.text();
  return { nfo, warnings, filename: match?.[1] ?? null };
}

function buildUploadForm(opts: {
  profile: string;
  category?: string;
  data: Record<string, unknown>;
  files: File[];
}): FormData {
  const form = new FormData();
  form.append("profile", opts.profile);
  if (opts.category) form.append("category", opts.category);
  form.append("data", JSON.stringify(opts.data ?? {}));
  for (const file of opts.files) form.append("files", file);
  return form;
}

/** Genere un NFO a partir de fichier(s) uploade(s) (POST /generate,
 * multipart) — l'equivalent de `curl -F files=@...` ou de la CLI, mais
 * depuis le navigateur. Demande toujours `?download=1` pour recuperer au
 * passage le nom de fichier impose par le profil (Content-Disposition) :
 * UN SEUL upload sert a la fois l'affichage et le telechargement (voir
 * `GeneratePage.tsx` -- reuploader pour le seul bouton "Telecharger" double
 * inutilement le temps d'attente sur des fichiers volumineux). */
export async function generateUpload(opts: {
  profile: string;
  category?: string;
  data: Record<string, unknown>;
  files: File[];
}): Promise<GenerateResult> {
  const resp = await safeFetch(`${getBaseUrl()}/generate?download=1`, {
    method: "POST",
    credentials: "include",
    body: buildUploadForm(opts),
  });
  const warnings = (resp.headers.get("X-Nfogen-Warnings") || "").split(" | ").filter(Boolean);
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      detail = (await resp.json()).detail ?? detail;
    } catch {
      // ignore
    }
    throw new ApiError(resp.status, detail);
  }
  const disposition = resp.headers.get("content-disposition") || "";
  const match = /filename="(.+?)"/.exec(disposition);
  const nfo = await resp.text();
  return { nfo, warnings, filename: match?.[1] ?? null };
}

/** Declenche un telechargement cote navigateur a partir d'un NFO deja
 * recupere (voir `generateUpload`) : pas de nouvel appel reseau, donc pas de
 * nouvel upload des fichiers source. */
export function downloadAsFile(nfo: string, filename: string): void {
  const blob = new Blob([nfo], { type: "text/plain;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** Meme mecanisme que `downloadAsFile`, mais a partir d'un Blob deja
 * recupere (export CSV, voir `gapscanExportCsv`) plutot que d'une chaine. */
export function downloadBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

// --------------------------------------------------------------------------- //
// GapScan (voir GAPSCAN.md) : comparateur bibliotheque locale <-> tracker.
// Identifiants Sonarr/Radarr globaux + identifiants de tracker namespaces
// par `profile` (AUTOMATION.md, sous-projet 4b), modifiables a chaud via
// PUT /gapscan/config (repli sur variables d'environnement cote serveur
// sinon, comme NFOGEN_C411_API_KEY pour le profil c411).
// --------------------------------------------------------------------------- //
export function gapscanConfig(profile = "c411"): Promise<GapscanConfig> {
  const params = new URLSearchParams();
  if (profile !== "c411") params.set("profile", profile);
  const qs = params.toString();
  return request<GapscanConfig>(`/gapscan/config${qs ? `?${qs}` : ""}`);
}

/** Enregistre cote serveur (base de donnees de nfogen) : seuls les
 * champs fournis changent, les autres restent inchanges. Les cles ne sont
 * jamais renvoyees, meme dans la reponse de cet appel. `tracker_*` sont
 * namespaces par `profile` (voir AUTOMATION.md, sous-projet 4b). */
export function gapscanConfigWrite(fields: GapscanConfigWrite, profile = "c411"): Promise<GapscanConfig> {
  return request<GapscanConfig>("/gapscan/config", {
    method: "PUT",
    body: JSON.stringify({ ...fields, profile }),
  });
}

/** `incremental` : reprend les titres deja couverts et inchanges du
 * dernier scan sans les reinterroger sur C411 (voir GAPSCAN.md, section
 * "Persistance des resultats + scan incremental"). `only` : ne scanne que
 * les films ou que les series, pour repartir la charge sur plusieurs
 * sessions (limite C411 confirmee : 15 requetes/min). `profile` : quel
 * tracker interroger (identifiants namespaces, voir AUTOMATION.md,
 * sous-projet 4b). `selection` (AUTOMATION.md, sous-projet 8, optionnel) :
 * cles opaques (voir LibraryItem.key) -- restreint le scan a ces items
 * precis, a priorite sur `only` cote serveur. */
export function gapscanRun(
  incremental = false,
  only?: "movies" | "series",
  profile = "c411",
  selection?: string[],
): Promise<{ status: string }> {
  const params = new URLSearchParams();
  if (incremental) params.set("incremental", "true");
  if (only) params.set("only", only);
  if (profile !== "c411") params.set("profile", profile);
  const qs = params.toString();
  return request(`/gapscan/run${qs ? `?${qs}` : ""}`, {
    method: "POST",
    ...(selection ? { body: JSON.stringify({ selection }) } : {}),
  });
}

/** GET /gapscan/library : inventaire local Radarr/Sonarr, ZERO appel
 * tracker (AUTOMATION.md, sous-projet 8) -- rechargement quasi instantane,
 * contrairement a gapscanRun(). Reprend le statut du DERNIER scan connu
 * (bulk ou cible) pour chaque item -- fusion Bibliotheque/Scan
 * ("ca fait doublon"). `status`/`trackerGenre` :
 * bases sur ce dernier scan connu, `"not_verified"` pour `status` cible
 * les items jamais scannes. `genre` reste la classification Radarr/Sonarr
 * (texte libre) -- distincte de `trackerGenre` (categorie C411). */
export function libraryResults(
  opts: {
    q?: string;
    mediaType?: "movie" | "series";
    genre?: string;
    trackerGenre?: "anime" | "documentaire";
    status?: LibraryStatus | "not_verified" | "upload_ready";
    addedSinceDays?: number;
    processed?: boolean;
    mediainfo?: MediainfoState;
    conformity?: ConformityState;
    sort?: string;
    order?: "asc" | "desc";
    page?: number;
    pageSize?: number;
    profile?: string;
  } = {},
): Promise<LibraryResultsPage> {
  const params = new URLSearchParams();
  if (opts.q) params.set("q", opts.q);
  if (opts.mediaType) params.set("media_type", opts.mediaType);
  if (opts.genre) params.set("genre", opts.genre);
  if (opts.trackerGenre) params.set("tracker_genre", opts.trackerGenre);
  if (opts.status) params.set("status", opts.status);
  if (opts.addedSinceDays !== undefined) params.set("added_since_days", String(opts.addedSinceDays));
  if (opts.processed !== undefined) params.set("processed", String(opts.processed));
  if (opts.mediainfo) params.set("mediainfo", opts.mediainfo);
  if (opts.conformity) params.set("conformity", opts.conformity);
  if (opts.sort) params.set("sort", opts.sort);
  if (opts.order) params.set("order", opts.order);
  params.set("page", String(opts.page ?? 1));
  params.set("page_size", String(opts.pageSize ?? 50));
  if (opts.profile) params.set("profile", opts.profile);
  return request<LibraryResultsPage>(`/gapscan/library?${params.toString()}`);
}

/** POST /gapscan/library/refresh : declenche une synchronisation
 * immediate de l'inventaire Bibliotheque (bouton "Rafraichir"). */
export function refreshLibrary(): Promise<{ status: string; synced_at: number | null; total: number }> {
  return request<{ status: string; synced_at: number | null; total: number }>(
    "/gapscan/library/refresh",
    { method: "POST" },
  );
}

/** POST /gapscan/mediainfo/analyze : analyse MediaInfo prioritaire (et
 * forcee) des fichiers des items selectionnes. */
export function analyzeMediainfo(keys: string[]): Promise<{ queued: number }> {
  return request<{ queued: number }>("/gapscan/mediainfo/analyze", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ keys }),
  });
}

export function mediainfoStatus(): Promise<MediainfoScanStatus> {
  return request<MediainfoScanStatus>("/gapscan/mediainfo/status");
}

export function pauseMediainfo(): Promise<MediainfoScanStatus> {
  return request<MediainfoScanStatus>("/gapscan/mediainfo/pause", { method: "POST" });
}

export function resumeMediainfo(): Promise<MediainfoScanStatus> {
  return request<MediainfoScanStatus>("/gapscan/mediainfo/resume", { method: "POST" });
}

/** GET /gapscan/staged : titres mis en scene, a seeder ou en seed. */
export function getStagedTitles(): Promise<StagedOverview> {
  return request<StagedOverview>("/gapscan/staged");
}

/** POST /gapscan/staged/recheck : reverifie sur le tracker les titres en
 * seed pas encore en ligne. */
export function recheckStaged(): Promise<{ checked: number }> {
  return request<{ checked: number }>("/gapscan/staged/recheck", { method: "POST" });
}

export function seedStaged(infohash: string): Promise<{ job_id: string }> {
  return request<{ job_id: string }>(`/gapscan/staged/${encodeURIComponent(infohash)}/seed`, { method: "POST" });
}

/** POST /gapscan/staged/{infohash}/replace : cross-seed du torrent C411
 * d'un doublon exact ; notre titre est retire une fois le seed lance. */
export function replaceStagedWithC411(infohash: string): Promise<{ job_id: string }> {
  return request<{ job_id: string }>(`/gapscan/staged/${encodeURIComponent(infohash)}/replace`, { method: "POST" });
}

/** POST /gapscan/staged/{infohash}/remove : retire le titre (torrent hors de
 * qBittorrent, fichiers de mise en scene supprimes, media jamais touche). */
export async function removeStaged(infohash: string): Promise<void> {
  await request<{ status: string }>(`/gapscan/staged/${encodeURIComponent(infohash)}/remove`, { method: "POST" });
}

/** POST /gapscan/staged/seed-all : une tache par titre, a la suite. */
export function seedAllStaged(): Promise<{ job_ids: string[] }> {
  return request<{ job_ids: string[] }>("/gapscan/staged/seed-all", { method: "POST" });
}

/** GET /gapscan/seed-status : ce qui est actuellement en seed sur
 * qBittorrent (lecture seule, aucune action possible depuis nfogen). */
export function seedStatus(): Promise<SeedingTorrent[]> {
  return request<SeedingTorrent[]>("/gapscan/seed-status");
}

export function gapscanStatus(): Promise<GapscanStatus> {
  return request<GapscanStatus>("/gapscan/status");
}

/** POST /gapscan/status/clear-log : vide le journal en direct du scan
 * (bouton "Vider les logs") sans toucher au reste de l'etat. */
export function clearGapscanLog(): Promise<{ status: string }> {
  return request<{ status: string }>("/gapscan/status/clear-log", { method: "POST" });
}

export function gapscanResults(
  opts: {
    status?: string;
    mediaType?: "movie" | "series";
    genre?: "anime" | "documentaire";
    page?: number;
    pageSize?: number;
    profile?: string;
  } = {},
): Promise<GapscanResultsPage> {
  const params = new URLSearchParams();
  if (opts.status) params.set("status", opts.status);
  if (opts.mediaType) params.set("media_type", opts.mediaType);
  if (opts.genre) params.set("genre", opts.genre);
  params.set("page", String(opts.page ?? 1));
  params.set("page_size", String(opts.pageSize ?? 50));
  if (opts.profile) params.set("profile", opts.profile);
  return request<GapscanResultsPage>(`/gapscan/results?${params.toString()}`);
}

export async function gapscanExportCsv(
  opts: {
    status?: string;
    mediaType?: "movie" | "series";
    genre?: "anime" | "documentaire";
    profile?: string;
  } = {},
): Promise<Blob> {
  const params = new URLSearchParams();
  if (opts.status) params.set("status", opts.status);
  if (opts.mediaType) params.set("media_type", opts.mediaType);
  if (opts.genre) params.set("genre", opts.genre);
  if (opts.profile) params.set("profile", opts.profile);
  const qs = params.toString();
  const resp = await safeFetch(`${getBaseUrl()}/gapscan/results/export.csv${qs ? `?${qs}` : ""}`, {
    credentials: "include",
  });
  if (!resp.ok) throw new ApiError(resp.status, resp.statusText);
  return resp.blob();
}

// --------------------------------------------------------------------------- //
// Preparation d'upload (AUTOMATION.md, sous-projet 4)
// --------------------------------------------------------------------------- //
/** Aucune ecriture disque cote serveur -- calcule uniquement les noms
 * proposes et les avertissements (voir nfogen/upload_prep.py:preview_upload).
 * Demarre EN TACHE DE FOND (un fichier
 * sans debit/frame rate video embarques peut forcer une analyse MediaInfo
 * tres longue) -- renvoie un job_id immediatement, suivi via
 * uploadPreviewJobStatus(). */
export function prepareUploadPreview(
  localPaths: string[],
  profile = "c411",
  titleOverride?: string,
  seasonPack?: SeasonPackRequest,
  titleContext?: {
    tmdb_id?: number;
    media_type?: "movie" | "tv";
    fallback_title?: string;
    /** Titre *arr : le fichier mis en scene garde son nom d'origine (reupload). */
    radarr_movie_id?: number;
    sonarr_series_id?: number;
  },
): Promise<{ job_id: string }> {
  return request<{ job_id: string }>("/gapscan/prepare-upload/preview", {
    method: "POST",
    body: JSON.stringify({
      local_paths: localPaths,
      profile,
      title_override: titleOverride,
      season_pack: seasonPack,
      tmdb_id: titleContext?.tmdb_id,
      media_type: titleContext?.media_type,
      fallback_title: titleContext?.fallback_title,
      radarr_movie_id: titleContext?.radarr_movie_id,
      sonarr_series_id: titleContext?.sonarr_series_id,
    }),
  });
}

export function uploadPreviewJobStatus(jobId: string): Promise<UploadPreviewJob> {
  return request<UploadPreviewJob>(`/gapscan/prepare-upload/preview-jobs/${encodeURIComponent(jobId)}`);
}

export function cancelUploadPreviewJob(jobId: string): Promise<{ status: string }> {
  return request<{ status: string }>(
    `/gapscan/prepare-upload/preview-jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" },
  );
}

/** Demarre la mise en scene + generation de .torrent EN TACHE DE FOND
 * (AUTOMATION.md, sous-projet 4c) -- renvoie un job_id immediatement,
 * suivi via commitJobStatus(). `identifiers` (AUTOMATION.md, sous-projet 8,
 * optionnel) : memes champs que sendToTracker() -- permet a nfogen
 * d'enregistrer ce Confirmer dans l'historique "deja traite". Omis :
 * corps identique au comportement historique (non-regression). */
export function prepareUploadCommit(
  releaseName: string,
  files: UploadPrepFile[],
  profile = "c411",
  identifiers?: {
    mediaType?: "movie" | "series";
    radarrMovieId?: number;
    sonarrSeriesId?: number;
    seasonNumber?: number;
  },
): Promise<{ job_id: string }> {
  return request<{ job_id: string }>("/gapscan/prepare-upload/commit", {
    method: "POST",
    body: JSON.stringify({
      release_name: releaseName,
      files,
      profile,
      ...(identifiers
        ? {
            media_type: identifiers.mediaType ?? "movie",
            radarr_movie_id: identifiers.radarrMovieId,
            sonarr_series_id: identifiers.sonarrSeriesId,
            season_number: identifiers.seasonNumber,
          }
        : {}),
    }),
  });
}

export function commitJobStatus(jobId: string): Promise<CommitJob> {
  return request<CommitJob>(`/gapscan/commit-jobs/${encodeURIComponent(jobId)}`);
}

export function listCommitJobs(): Promise<CommitJob[]> {
  return request<CommitJob[]>("/gapscan/commit-jobs");
}

export function cancelCommitJob(jobId: string): Promise<{ status: string }> {
  return request<{ status: string }>(`/gapscan/commit-jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
  });
}

/** Demarre la verification approfondie EN TACHE DE FOND (AUTOMATION.md,
 * sous-projet 7) -- renvoie un job_id immediatement, suivi via
 * integrityJobStatus(). Jamais appelee pour un brouillon, uniquement
 * avant "Uploader directement" (voir UploadPrepPanel.tsx). */
export function verifyIntegrity(stagedPath: string): Promise<{ job_id: string }> {
  return request<{ job_id: string }>("/gapscan/verify-integrity", {
    method: "POST",
    body: JSON.stringify({ staged_path: stagedPath }),
  });
}

export function integrityJobStatus(jobId: string): Promise<IntegrityJob> {
  return request<IntegrityJob>(`/gapscan/integrity-jobs/${encodeURIComponent(jobId)}`);
}

export function cancelIntegrityJob(jobId: string): Promise<{ status: string }> {
  return request<{ status: string }>(`/gapscan/integrity-jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
  });
}

export function startSeedMatch(
  key: string, guid: string, releaseName: string, profile = "c411",
): Promise<{ job_id: string }> {
  return request<{ job_id: string }>(`/gapscan/seed-match/start?profile=${encodeURIComponent(profile)}`, {
    method: "POST",
    body: JSON.stringify({ key, guid, release_name: releaseName }),
  });
}

export function seedMatchJobStatus(jobId: string): Promise<SeedMatchJob> {
  return request<SeedMatchJob>(`/gapscan/seed-match-jobs/${encodeURIComponent(jobId)}`);
}

export function cancelSeedMatchJob(jobId: string): Promise<{ status: string }> {
  return request<{ status: string }>(`/gapscan/seed-match-jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: "POST",
  });
}

/** Cree (ou met a jour si draftId deja connu) un BROUILLON sur le tracker
 * pour UN groupe deja confirme -- n'entre JAMAIS en file de moderation
 * tout seul (voir AUTOMATION.md, sous-projet 5, decision 6), SAUF si
 * `direct: true` (retour d'un membre de l'equipe C411, 2026-09-07 : vrai
 * endpoint d'upload direct, `POST /api/torrents`, part reellement en
 * moderation -- `draftId` alors ignore, pas de notion de mise a jour). */
export function sendToTracker(params: {
  releaseName: string;
  stagedPath: string;
  torrentPath: string;
  nfoPath: string;
  profile?: string;
  mediaType?: "movie" | "series";
  radarrMovieId?: number;
  sonarrSeriesId?: number;
  tmdbId?: number;
  tvdbId?: number;
  genre?: "anime" | "documentaire";
  seasonNumber?: number;
  draftId?: number | string;
  direct?: boolean;
  /** Upload direct seulement : torrent marque exclusif au tracker. */
  exclusive?: boolean;
}): Promise<SendToTrackerResult> {
  return request<SendToTrackerResult>("/gapscan/prepare-upload/send", {
    method: "POST",
    body: JSON.stringify({
      release_name: params.releaseName,
      staged_path: params.stagedPath,
      torrent_path: params.torrentPath,
      nfo_path: params.nfoPath,
      profile: params.profile ?? "c411",
      media_type: params.mediaType ?? "movie",
      radarr_movie_id: params.radarrMovieId,
      sonarr_series_id: params.sonarrSeriesId,
      tmdb_id: params.tmdbId,
      tvdb_id: params.tvdbId,
      genre: params.genre,
      season_number: params.seasonNumber,
      draft_id: params.draftId,
      direct: params.direct ?? false,
      exclusive: params.exclusive ?? false,
    }),
  });
}

// --------------------------------------------------------------------------- //
// Registre des taches de fond
// --------------------------------------------------------------------------- //
export function getTasks(recent?: number): Promise<TasksResponse> {
  const query = recent === undefined ? "" : `?recent=${encodeURIComponent(String(recent))}`;
  return request<TasksResponse>(`/tasks${query}`);
}

/** Titres uploadables cote slot, par type, verdict et conformite. */
export function getUploadReady(profile?: string): Promise<UploadReadyCounts> {
  const query = profile ? `?profile=${encodeURIComponent(profile)}` : "";
  return request<UploadReadyCounts>(`/gapscan/library/upload-ready${query}`);
}

/** Tableau de bord d'administration (services, stats, stockage, erreurs). */
export function getDashboard(): Promise<DashboardResponse> {
  return request<DashboardResponse>("/dashboard");
}

/** 404 : tache inconnue ou deja terminee ; 409 : non annulable ici. */
export function cancelTask(id: string): Promise<{ cancelled: boolean }> {
  return request<{ cancelled: boolean }>(`/tasks/${encodeURIComponent(id)}/cancel`, { method: "POST" });
}
