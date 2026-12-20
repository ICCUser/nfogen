// Types miroir de nfogen/rules.schema.json et des reponses de nfogen/api.py.
// Toute evolution du schema cote Python doit se refleter ici.

export type TokenLevel = "required" | "recommended";

export interface Token {
  name: string;
  pattern: string;
  level?: TokenLevel;
  group?: string;
  error?: string;
  warning?: string;
}

export type Comparator = "int_equals" | "codec_alias";

export interface CrossCheck {
  capture: string;
  metadata_field: string;
  comparator: Comparator;
  message: string;
  aliases?: Record<string, string[]>;
}

export interface TrackLanguageCheck {
  metadata_field: string;
  label: string;
  hint_capture?: string;
  warn_if_empty?: string;
}

export interface NameProposalConfig {
  template?: string;
  language_aliases?: Record<string, string>;
}

export interface CategoryRules {
  requires_field?: string;
  doc?: string;
  example?: string;
  forbid_spaces?: boolean;
  forbid_non_ascii?: boolean;
  tokens?: Token[];
  require_one_of_groups?: Record<string, string>;
  filename_template?: string;
  cross_checks?: CrossCheck[];
  track_language_checks?: TrackLanguageCheck[];
  name_proposal?: NameProposalConfig;
}

export interface NameProposal {
  name: string | null;
  fields: Record<string, string>;
  warnings: string[];
}

export const CATEGORIES = ["video", "audio", "game", "ebook", "print3d"] as const;
export type Category = (typeof CATEGORIES)[number];

/** Reglages propres au TRACKER (pas a une categorie de media) -- voir
 * AUTOMATION.md, sous-projet 4b / nfogen/rules.schema.json $defs.tracker. */
export interface TrackerRules {
  display_name?: string;
  torznab_categories?: Record<string, string[]>;
  audio_language_codes?: Record<string, string>;
  min_request_interval_seconds?: number;
  torrent_piece_sizes?: { max_bytes?: number; piece_size: number }[];
}

export type RulesDocument = Partial<Record<Category, CategoryRules>> & { tracker?: TrackerRules };

export type TemplatesDocument = Partial<Record<Category, string>>;

export interface ManagedProfile {
  name: string;
  rules: RulesDocument;
  templates: TemplatesDocument;
}

export interface ProfilesByCategory {
  [profile: string]: string[];
}

export interface GenerateResult {
  nfo: string;
  warnings: string[];
  filename: string | null;
}

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

// --------------------------------------------------------------------------- //
// GapScan (nfogen/gapscan.py, voir GAPSCAN.md) : comparateur bibliotheque
// locale (Sonarr/Radarr) <-> catalogue C411. Types miroir des dataclasses
// Python (dataclasses.asdict cote serveur, memes noms de champs).
// --------------------------------------------------------------------------- //
export type GapStatus = "absent" | "quality_gap" | "language_gap" | "covered" | "error";
/** Verdict de slot du tracker (voir nfogen/slots.py), qui remplace le statut
 * brut du scan dans la Bibliotheque quand le profil declare des slots. */
export type SlotStatus = "slot_free" | "beats_occupant" | "coexist" | "beaten" | "no_slot";
/** Fichier local deja present sur le tracker (taille exacte, voir on_tracker.py). */
export type LibraryStatus = GapStatus | SlotStatus | "on_tracker";

export interface ReleaseQuality {
  raw: string;
  resolution: number | null;
  source: string | null;
  codec: string | null;
  languages: string[];
  multi: boolean;
  pure: boolean;
}

export interface C411Match {
  title: string;
  guid: string;
  link: string;
  size: number | null;
  seeders: number | null;
  peers: number | null;
  grabs: number | null;
  category: string | null;
  infohash: string | null;
  imdb_id: string | null;
  tmdb_id: string | null;
  download_volume_factor: number;
  upload_volume_factor: number;
  pub_date: string | null;
  quality: ReleaseQuality;
}

export interface GapResult {
  media_type: "movie" | "series";
  title: string;
  year: number | null;
  season_number: number | null;
  imdb_id: string | null;
  tmdb_id: string | null;
  tvdb_id: number | null;
  status: GapStatus;
  local_quality: ReleaseQuality;
  c411_matches: C411Match[];
  has_freeleech_alternative: boolean;
  has_double_upload_window: boolean;
  /** Detail si status === "error" (C411 injoignable pour ce titre), sinon null. */
  error: string | null;
  /** Chemin(s) local(aux) reels apres resolution du mapping distant/local
   * (voir AUTOMATION.md, sous-projet 1). Vide/false si non resolu. */
  local_paths: string[];
  path_resolved: boolean;
  path_error: string | null;
  /** "anime"/"documentaire" d'apres la categorie C411 du premier match
   * trouve ; null si standard OU si aucun match (voir GAPSCAN.md). */
  genre: "anime" | "documentaire" | null;
  /** Identifiant Radarr/Sonarr interne (l'un ou l'autre selon media_type)
   * -- permet de recuperer des metadonnees de presentation a la demande
   * au moment d'un envoi vers un tracker (AUTOMATION.md, sous-projet 5). */
  radarr_movie_id: number | null;
  sonarr_series_id: number | null;
}

/** GET /gapscan/results : pagination cote serveur (voir GAPSCAN.md,
 * "Filtre type/genre + pagination serveur"). */
export interface GapscanResultsPage {
  items: GapResult[];
  total: number;
}

export type GapscanState = "idle" | "running" | "done" | "error";

/** Une ligne du journal en direct d'un scan (voir ce qu'un scan est en train de faire, pas seulement
 * un compteur) -- ne se vide pas seul a la fin du scan, voir
 * clearGapscanLog(). */
export interface GapscanLogEntry {
  title: string;
  year: number | null;
  media_type: "movie" | "series";
  season_number: number | null;
  status: GapStatus;
}

export interface GapscanStatus {
  state: GapscanState;
  total: number;
  processed: number;
  started_at: number | null;
  finished_at: number | null;
  error: string | null;
  log: GapscanLogEntry[];
}

export interface GapscanConfig {
  profile: string;
  tracker_configured: boolean;
  tracker_base_url: string | null;
  sonarr_configured: boolean;
  sonarr_url: string | null;
  radarr_configured: boolean;
  radarr_url: string | null;
  sonarr_path_mappings: Record<string, string>;
  radarr_path_mappings: Record<string, string>;
  /** true si une adresse d'annonce est enregistree pour ce profil --
   * jamais la valeur elle-meme (contient le passkey du compte). */
  tracker_announce_url_configured: boolean;
  staging_dir: string | null;
  qbittorrent_configured: boolean;
  qbittorrent_url: string | null;
  qbittorrent_verify_ssl: boolean;
  tmdb_configured: boolean;
  /** Seed automatique de chaque titre des sa mise en scene. */
  auto_seed?: boolean;
}

/** PUT /gapscan/config : chaque champ omis reste inchange cote serveur.
 * `tracker_*` sont namespaces par `profile` (voir AUTOMATION.md,
 * sous-projet 4b). */
export interface GapscanConfigWrite {
  profile?: string;
  tracker_api_key?: string;
  tracker_base_url?: string;
  tracker_announce_url?: string;
  sonarr_url?: string;
  sonarr_api_key?: string;
  radarr_url?: string;
  radarr_api_key?: string;
  sonarr_path_mappings?: Record<string, string>;
  radarr_path_mappings?: Record<string, string>;
  staging_dir?: string;
  qbittorrent_url?: string;
  qbittorrent_username?: string;
  qbittorrent_password?: string;
  qbittorrent_verify_ssl?: boolean;
  tmdb_api_key?: string;
  auto_seed?: boolean;
}

// --------------------------------------------------------------------------- //
// Bibliotheque locale (AUTOMATION.md, sous-projet 8) : inventaire brut
// Radarr/Sonarr, zero appel tracker. Type miroir de nfogen/gapscan_library.py:LibraryItem.
// --------------------------------------------------------------------------- //
export interface LibraryItem {
  media_type: "movie" | "series";
  title: string;
  year: number | null;
  season_number: number | null;
  imdb_id: string | null;
  tvdb_id: number | null;
  tmdb_id: string | null;
  genres: string[];
  added_at: number | null;
  local_quality: ReleaseQuality;
  radarr_movie_id: number | null;
  sonarr_series_id: number | null;
  already_processed: boolean;
  last_processed_at: number | null;
  /** Cle opaque (voir gapscan.movie_key/series_key) -- a renvoyer telle
   * quelle dans `gapscanRun(..., selection)` pour cibler cet item. */
  key: string;
  /** Statut du DERNIER scan connu (bulk ou cible) -- `null` si ce titre
   * n'a jamais ete verifie sur le tracker (fusion Bibliotheque/Scan,
   * AUTOMATION.md sous-projet 8). Jamais
   * rafraichi par un simple rechargement de la bibliotheque. */
  status: LibraryStatus | null;
  checked_at: number | null;
  has_freeleech_alternative: boolean;
  has_double_upload_window: boolean;
  error: string | null;
  local_paths: string[];
  path_resolved: boolean;
  path_error: string | null;
  /** Categorie C411 du match trouve (voir gapscan.genre_of) -- DISTINCT de
   * `genres` (Radarr/Sonarr) : les deux classifications restent
   * volontairement independantes. */
  tracker_genre: "anime" | "documentaire" | null;
  /** Tag d'equipe -- extrait du
   * scene_name Radarr/Sonarr, `null` si aucun tag detecte. */
  team: string | null;
  /** Present uniquement si status == "covered" ET une SEULE release
   * C411 correspond exactement (taille + team + resolution/source/
   * codec/langues) -- permet de proposer un seed sans re-upload. */
  seed_match: { guid: string; release_name: string } | null;
  /** Taille en octets (deja connue cote Radarr/Sonarr) --
   * colonne manquante pour comprendre certains
   * ecarts de temps de traitement entre fichiers. */
  size_bytes: number | null;
  /** Chemins locaux de chaque fichier d'apres Radarr/Sonarr (correspondance
   * de chemins, connus meme sans verification tracker). Optionnel : ancien
   * inventaire en cache. */
  file_paths?: string[];
  /** Etat de l'analyse MediaInfo : null sans fichier connu. */
  mediainfo_state?: MediainfoState | null;
  mediainfo_done?: number;
  mediainfo_total?: number;
  /** Conformite aux regles techniques du tracker : null sans fichier connu
   * ou si le profil n'en declare pas. */
  conformity_state?: ConformityState | null;
  conformity_ok?: number;
  conformity_total?: number;
  conformity_reasons?: string[];
  /** Slot du tracker retenu, slot principal (bonus), raison affichee au
   * survol (aussi pour un slot indeterminable, statut null), et slot deduit
   * d'un nom de torrent incomplet. */
  slot_code?: string | null;
  slot_main?: boolean;
  slot_reason?: string | null;
  slot_estimated?: boolean;
  /** Release du tracker de meme taille exacte (statut "on_tracker"). */
  on_tracker_release?: { name: string; guid: string; infohash: string | null } | null;
  /** Le torrent C411 de ce titre tourne deja dans qBittorrent (cross-seed). */
  cross_seeded?: boolean;
}

export type MediainfoState = "analyzed" | "pending" | "stale" | "error";

export type ConformityState = "conforme" | "non_conforme" | "partiel" | "inconnu";

/** Verdicts de slot qui permettent un upload (filtre "upload_ready"). */
export type UploadReadyVerdict = "slot_free" | "beats_occupant" | "coexist";

/** GET /gapscan/library/upload-ready : titres uploadables cote slot, par
 * type, verdict et conformite (memes calculs que les filtres de la
 * Bibliotheque). */
export type UploadReadyCounts = Record<
  "movie" | "series",
  Record<UploadReadyVerdict, Record<ConformityState, number>>
>;

/** GET /gapscan/mediainfo/status : analyse MediaInfo de fond. */
export interface MediainfoScanStatus {
  state: "idle" | "running" | "paused";
  pause_reason: "manual" | "busy" | null;
  current: string | null;
  queued: number;
  done_in_batch: number;
  batch_total: number;
}

/** Groupe de saisons consecutives d'une meme serie, meme equipe, propose
 * en pack. Voir
 * gapscan_library.detect_season_packs. */
export interface SeasonPackSuggestion {
  sonarr_series_id: number;
  title: string;
  year: number | null;
  team: string;
  season_numbers: number[];
  is_full_series: boolean;
  item_keys: string[];
}

export interface LibraryResultsPage {
  items: LibraryItem[];
  total: number;
  season_packs: SeasonPackSuggestion[];
  // Optionnels (pas juste `| null`) : les tests existants construisent des
  // reponses mockees sans ces 3 champs,
  // cache local de l'inventaire Bibliotheque (voir GAPSCAN.md).
  synced_at?: number | null;
  last_attempt_at?: number | null;
  last_attempt_error?: string | null;
}

/** Payload envoye a POST /gapscan/prepare-upload/preview pour fusionner
 * plusieurs saisons (memes team) en un seul groupe d'upload "INTEGRALE"
 * (AUTOMATION.md, sous-projet 8 -- pack de saisons). */
export interface SeasonPackSeasonFilesRequest {
  season_number: number;
  local_paths: string[];
}

export interface SeasonPackRequest {
  title: string;
  team: string;
  is_full_series: boolean;
  seasons: SeasonPackSeasonFilesRequest[];
}

// --------------------------------------------------------------------------- //
// Mes seeds : titres mis en scene (un .torrent cree par nfogen dans le
// dossier de mise en scene), a seeder ou deja en seed dans qBittorrent.
// --------------------------------------------------------------------------- //
export interface StagedBlock {
  kind: "on_tracker" | "beaten" | "no_slot" | "light_marker";
  message: string;
  c411_name: string | null;
}

export interface StagedTitle {
  release_name: string;
  /** null : .torrent illisible (voir `error`). */
  infohash: string | null;
  error: string | null;
  state: "to_seed" | "seeding";
  /** null : pas encore verifie sur le tracker. */
  on_c411: boolean | null;
  /** Raison du dernier echec de mise en seed. */
  reason: string | null;
  staged_at: number;
  seeded_at: number | null;
  auto: boolean;
  /** Tache "Mise en seed" en cours pour ce titre. */
  job_id: string | null;
  /** Raison pour laquelle ce titre ne partira pas sur C411 (doublon exact,
   * slot battu ou absent, marqueur HDLight faux), ou null. */
  block?: StagedBlock | null;
}

export interface StagedOverview {
  items: StagedTitle[];
  qbittorrent_error: string | null;
  auto_seed: boolean;
}

/** GET /gapscan/seed-status : lecture seule de ce qui est actuellement
 * en seed sur qBittorrent ("je voudrais
 * s'avoir ce que je seed actuellement via mon qbit"). Reponse brute de
 * `GET /api/v2/torrents/info` (voir nfogen/qbittorrent_client.py) : bien
 * plus de champs existent cote qBittorrent, seuls ceux affiches ici sont
 * types -- l'index signature laisse passer le reste sans le rejeter. */
export interface SeedingTorrent {
  name: string;
  size: number;
  progress: number;
  ratio: number;
  state: string;
  upspeed: number;
  added_on: number;
  [extra: string]: unknown;
}

// --------------------------------------------------------------------------- //
// Preparation d'upload (AUTOMATION.md, sous-projet 4) : nommage -> mise en
// scene + .torrent, a partir des chemins locaux deja resolus par GapScan.
// --------------------------------------------------------------------------- //
export interface UploadPrepFile {
  source_path: string;
  staged_name: string;
}

export interface UploadGroupProposal {
  /** null si aucune proposition n'a pu etre calculee pour ce groupe. */
  release_name: string | null;
  files: UploadPrepFile[];
  warnings: string[];
  /** true : ce groupe ne peut pas etre confirme (voir warnings pour le detail). */
  blocked: boolean;
}

export interface UploadCommitResult {
  release_name: string;
  staged_path: string;
  torrent_path: string;
  nfo_path: string;
}

/** POST /gapscan/prepare-upload/commit ne bloque plus : cree une tache de
 * fond suivie via job_id (AUTOMATION.md, sous-projet 4c). */
export type CommitJobState =
  | "queued"
  | "staging"
  | "generating_nfo"
  | "building_torrent"
  | "done"
  | "error"
  | "cancelled";

/** Copie en cours pendant l'etape `staging` (nfogen/transfer_rate.py).
 * `rate_bps`/`eta_seconds` : null tant que le serveur ne les connait pas. */
export interface TransferInfo {
  bytes_done: number;
  bytes_total: number;
  rate_bps: number | null;
  eta_seconds: number | null;
}

export interface CommitJob {
  job_id: string;
  release_name: string;
  state: CommitJobState;
  /** 0-100, relatif a l'ETAPE EN COURS (state). */
  percent: number;
  started_at: number;
  finished_at: number | null;
  error: string | null;
  result: UploadCommitResult | null;
  /** Present seulement pendant la copie (etape `staging`). */
  transfer?: TransferInfo | null;
}

/** POST /gapscan/verify-integrity + GET /gapscan/integrity-jobs/{id}
 * (AUTOMATION.md, sous-projet 7 -- verification approfondie du fichier
 * video). Meme patron que CommitJob : tache de fond suivie en polling,
 * jamais de blocage de la page sur un gros fichier. */
export type IntegrityJobState = "queued" | "verifying" | "done" | "error" | "cancelled";

export interface VideoIntegrityReport {
  passed: boolean;
  errors: string[];
  warnings: string[];
}

export interface IntegrityJob {
  job_id: string;
  state: IntegrityJobState;
  /** 0-100. */
  percent: number;
  started_at: number;
  finished_at: number | null;
  /** Erreur d'EXECUTION du job (ffmpeg absent, exception) -- distincte
   * d'un rapport `result.passed = false` (echec de VERIFICATION). */
  error: string | null;
  result: VideoIntegrityReport | null;
}

/** POST /gapscan/prepare-upload/preview + GET .../preview-jobs/{id}
 * ("j'ai le film Bernie qui est ultra
 * long [...] juste Calcul de l'apercu [...] je me suis fait avoir" -- un
 * fichier sans debit/frame rate video embarques force une analyse
 * MediaInfo complete, potentiellement tres longue). Meme patron que
 * IntegrityJob : tache de fond suivie en polling, jamais de blocage du
 * formulaire sur un gros fichier. `processed`/`total` : progression par
 * fichier (utile surtout pour un pack multi-saisons -- un film seul
 * passe directement de 0 a 1). */
export type UploadPreviewJobState = "analyzing" | "done" | "error" | "cancelled";

export interface UploadPreviewJob {
  job_id: string;
  state: UploadPreviewJobState;
  processed: number;
  total: number;
  started_at: number;
  finished_at: number | null;
  error: string | null;
  result: UploadGroupProposal[] | null;
}

/** POST /gapscan/seed-match/start + GET /gapscan/seed-match-jobs/{id}
 * (seed d'une release C411 deja
 * possedee, sans re-upload). Meme patron que IntegrityJob. */
export type SeedMatchJobState = "downloading" | "checking" | "done" | "mismatch" | "error" | "cancelled";

export interface SeedMatchJob {
  job_id: string;
  state: SeedMatchJobState;
  started_at: number;
  finished_at: number | null;
  error: string | null;
  result: { warning: string | null } | null;
}

/** POST /gapscan/prepare-upload/send : cree/met a jour un BROUILLON C411
 * -- n'entre jamais en file de moderation tout seul (voir AUTOMATION.md,
 * sous-projet 5, decision 6). */
export interface SendToTrackerResult {
  draft_id: number | string;
  draft_url: string;
  duplicate_warning: string | null;
  /** Non null si Pays/Créateur(s)/Note TMDB/lien IMDB manqueront dans la
   * description faute de clé API TMDB configurée (retour C411, 2026-09-07 :
   * ces éléments sont obligatoires) -- jamais bloquant. */
  presentation_warning: string | null;
  /** Non null si l'ajout automatique à qBittorrent (upload direct
   * uniquement, voir AUTOMATION.md sous-projet 6) a échoué ou n'a pas pu
   * avoir lieu (qBittorrent non configuré) -- jamais bloquant, l'upload
   * C411 a déjà réussi à ce stade. Toujours null en mode brouillon. */
  seed_warning: string | null;
}

// --------------------------------------------------------------------------- //
// Registre des taches de fond (GET /tasks, POST /tasks/{id}/cancel)
// --------------------------------------------------------------------------- //
export type TaskKind =
  | "commit"
  | "integrity"
  | "upload_preview"
  | "seed_match"
  | "stage_seed"
  | "gapscan"
  | "library_sync"
  | "mediainfo_scan";

export type TaskState = "queued" | "running" | "done" | "error" | "cancelled" | "interrupted" | "mismatch";

export interface Task {
  id: string;
  kind: TaskKind;
  title: string;
  state: TaskState;
  step: string | null;
  /** 0-100, ou null si la progression est inconnue. */
  percent: number | null;
  /** Horodatages epoch en secondes (float). */
  created_at: number;
  started_at: number | null;
  finished_at: number | null;
  error: string | null;
  result: unknown;
  /** Copie en cours (taches actives seulement, jamais persiste). */
  transfer?: TransferInfo | null;
  cancellable: boolean;
}

/** Cadence des requetes tracker d'un profil (nfogen/tracker_pacer.py). */
export interface PacerStatus {
  base_interval: number;
  current_interval: number;
  /** Epoch en secondes, ou null hors pause. */
  paused_until: number | null;
  last_rate_limited_at: number | null;
  requests_last_minute: number;
}

export interface TasksResponse {
  active: Task[];
  queued: Task[];
  recent: Task[];
  pacers: Record<string, PacerStatus>;
}

/** GET /dashboard (nfogen/dashboard.py) -- tableau de bord d'administration. */
export type ServiceState = "ok" | "degraded" | "error" | "unconfigured";

export interface DashboardService {
  id: "radarr" | "sonarr" | "qbittorrent" | "c411" | "tmdb";
  label: string;
  state: ServiceState;
  /** Phrase courte deja en francais, jamais d'URL ni de cle. */
  detail: string;
  checked_at: number | null;
}

export interface DashboardStats {
  sent_7d: number;
  sent_prev_7d: number;
  committed_7d: number;
  commit_success_7d: { done: number; failed: number };
  gapscan_missing: number | null;
  gapscan_saved_at: number | null;
  seed_queue: number;
  /** 14 jours, le plus ancien d'abord ; `date` au format AAAA-MM-JJ. */
  sent_per_day: { date: string; count: number }[];
}

export interface DashboardStorage {
  staging_dir_configured: boolean;
  staging_dir_exists: boolean;
  staging_free: number | null;
  staging_total: number | null;
  db_bytes: number | null;
}

export interface DashboardError {
  id: string;
  kind: TaskKind;
  title: string;
  state: TaskState;
  finished_at: number | null;
  error: string | null;
}

export interface DashboardResponse {
  version: string;
  started_at: number;
  generated_at: number;
  services: DashboardService[];
  stats: DashboardStats;
  storage: DashboardStorage;
  tasks: { running: number; queued: number };
  recent_errors: DashboardError[];
  /** Dernier message webhook recu par source (absent : serveur plus ancien). */
  webhooks?: Record<"radarr" | "sonarr", DashboardWebhook | null>;
}

export interface DashboardWebhook {
  at: number;
  event: string;
}
