import type { TaskKind, TaskState } from "../api/types";

export const KIND_LABELS: Record<TaskKind, string> = {
  gapscan: "Scan GapScan",
  library_sync: "Synchro Bibliothèque",
  upload_preview: "Prévisualisation",
  commit: "Mise en scène",
  integrity: "Vérification d'intégrité",
  seed_match: "Correspondance seed",
  stage_seed: "Mise en seed",
  mediainfo_scan: "Analyse MediaInfo",
};

export const STATE_LABELS: Record<TaskState, string> = {
  queued: "en attente",
  running: "en cours",
  done: "terminée",
  error: "erreur",
  cancelled: "annulée",
  interrupted: "interrompue",
  mismatch: "non conforme",
};

// Correspondance validee sur maquette (2026-12-10) -- jetons du theme
// uniquement (index.css), le mode sombre suit automatiquement.
export const STATE_BADGE_CLASS: Record<TaskState, string> = {
  queued: "bg-surface-2 text-ink-dim",
  running: "bg-accent/15 text-accent-ink",
  done: "bg-good-bg text-good",
  error: "bg-crit-bg text-crit",
  cancelled: "bg-surface-2 text-ink-dim",
  interrupted: "bg-surface-2 text-ink-dim",
  mismatch: "bg-warn-bg text-warn",
};
