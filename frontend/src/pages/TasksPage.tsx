import { useEffect, useRef, useState } from "react";
import { Gauge, PauseCircle } from "lucide-react";
import { cancelTask, getTasks, mediainfoStatus, pauseMediainfo, resumeMediainfo } from "../api/client";
import type { MediainfoScanStatus, PacerStatus, Task, TasksResponse } from "../api/types";
import Button from "../components/Button";
import InlineBanner from "../components/InlineBanner";
import PageToolbar from "../components/PageToolbar";
import ProgressBar from "../components/ProgressBar";
import { formatTransfer } from "../lib/transfer";
import { KIND_LABELS, STATE_BADGE_CLASS, STATE_LABELS } from "../lib/taskLabels";

const POLL_MS = 2000;
const RECENT_LIMIT = 50;

/** Etapes remontees par les runners (handle.progress) -- jamais de
 * libelle brut affiche quand une traduction existe. */
const STEP_LABELS: Record<string, string> = {
  queued: "En attente",
  staging: "Mise en scène",
  generating_nfo: "Génération du .nfo",
  building_torrent: "Génération du torrent",
  verifying: "Vérification du fichier",
  analyzing: "Analyse MediaInfo",
  downloading: "Téléchargement du .torrent",
  checking: "Contrôle des fichiers",
  scan: "Scan",
};

function formatDuration(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ${String(s % 60).padStart(2, "0")} s`;
  const h = Math.floor(m / 60);
  return `${h} h ${String(m % 60).padStart(2, "0")} min`;
}

/** Duree depuis les horodatages DU REGISTRE (jamais ceux d'un runner) :
 * started_at -> finished_at (ou maintenant) ; en file, temps d'attente
 * depuis created_at. Une tache terminee sans jamais avoir demarre
 * (annulee en file) n'a pas de duree d'execution. */
function durationLabel(task: Task, nowSec: number): string | null {
  if (task.state === "queued") return `en attente depuis ${formatDuration(nowSec - task.created_at)}`;
  if (task.started_at === null) return null;
  return formatDuration((task.finished_at ?? nowSec) - task.started_at);
}

function formatInterval(seconds: number): string {
  const rounded = seconds < 10 ? Math.round(seconds * 10) / 10 : Math.round(seconds);
  return rounded.toLocaleString("fr-FR", { maximumFractionDigits: 1 });
}

function formatClock(epochSec: number): string {
  return new Date(epochSec * 1000).toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
}

function PacerHeader({ pacers, nowSec }: { pacers: Record<string, PacerStatus>; nowSec: number }) {
  const entries = Object.entries(pacers);
  if (entries.length === 0) return null;
  return (
    <div className="mb-4 space-y-2">
      {entries.map(([name, pacer]) => {
        const paused = pacer.paused_until !== null && pacer.paused_until > nowSec;
        const label = `${name.toUpperCase()} : 1 requête / ${formatInterval(pacer.current_interval)} s`;
        return (
          <div
            key={name}
            role="status"
            className={`flex items-center gap-2 rounded-md border px-4 py-2 text-sm ${
              paused ? "border-warn bg-warn-bg text-warn" : "border-line bg-info-bg text-info"
            }`}
          >
            {paused ? <PauseCircle size={14} aria-hidden="true" /> : <Gauge size={14} aria-hidden="true" />}
            <span>{label}</span>
            {paused && <span>— en pause jusqu'à {formatClock(pacer.paused_until as number)}</span>}
          </div>
        );
      })}
    </div>
  );
}

/** Analyse MediaInfo de fond : etat, fichier en cours et pause manuelle.
 * Absente quand l'analyse n'a rien a faire. */
function MediainfoPanel({
  status,
  busy,
  onToggle,
}: {
  status: MediainfoScanStatus;
  busy: boolean;
  onToggle: (pause: boolean) => void;
}) {
  if (status.state === "idle") return null;
  const manual = status.state === "paused" && status.pause_reason === "manual";
  let label = "En cours";
  if (manual) label = "En pause";
  else if (status.state === "paused") label = "En pause (upload en cours)";
  return (
    <section
      aria-label="Analyse MediaInfo"
      className="mb-4 flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border border-line bg-surface px-4 py-2 text-sm"
    >
      <span className="font-medium text-ink">Analyse MediaInfo</span>
      <span className="text-ink-dim">{label}</span>
      {status.current && <span className="min-w-0 break-all font-mono text-xs text-ink-dim">{status.current}</span>}
      {status.batch_total > 0 && (
        <span className="whitespace-nowrap text-xs text-ink-faint">
          {status.done_in_batch} / {status.batch_total}
        </span>
      )}
      <Button variant="link-muted" className="ml-auto text-xs" onClick={() => onToggle(!manual)} disabled={busy}>
        {manual ? "Reprendre" : "Mettre en pause"}
      </Button>
    </section>
  );
}

function TaskRow({
  task,
  nowSec,
  cancelling,
  onCancel,
}: {
  task: Task;
  nowSec: number;
  cancelling: boolean;
  onCancel: (task: Task) => void;
}) {
  const duration = durationLabel(task, nowSec);
  const step = task.step ? (STEP_LABELS[task.step] ?? task.step) : null;
  return (
    <li className="space-y-2 rounded-md border border-line bg-surface p-3">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span className="text-xs font-medium text-ink-dim">{KIND_LABELS[task.kind] ?? task.kind}</span>
        <span className="min-w-0 flex-1 break-all font-mono text-sm text-ink">{task.title}</span>
        <span className={`whitespace-nowrap rounded-full px-2 py-0.5 text-xs ${STATE_BADGE_CLASS[task.state]}`}>
          {STATE_LABELS[task.state] ?? task.state}
        </span>
        {duration && <span className="whitespace-nowrap text-xs text-ink-faint">{duration}</span>}
        {task.cancellable && (
          <Button
            variant="link-danger"
            className="text-xs"
            onClick={() => onCancel(task)}
            disabled={cancelling}
            aria-label={`Annuler ${task.title}`}
          >
            Annuler
          </Button>
        )}
      </div>
      {task.state === "running" && (
        <div className="space-y-1">
          <ProgressBar value={task.percent} label={`Progression ${task.title}`} pollMs={POLL_MS} size="sm" />
          <p className="text-xs text-ink-dim">
            {step ?? "En cours"}
            {task.percent !== null && ` — ${Math.round(task.percent)}%`}
            {task.transfer && ` · ${formatTransfer(task.transfer)}`}
          </p>
        </div>
      )}
      {task.error && (
        <details className="text-xs">
          <summary className="cursor-pointer text-ink-dim hover:text-ink">
            {task.state === "error" ? "Voir l'erreur" : "Voir le message"}
          </summary>
          <p className={`mt-1 whitespace-pre-wrap break-words ${task.state === "error" ? "text-crit" : "text-ink-dim"}`}>
            {task.error}
          </p>
        </details>
      )}
    </li>
  );
}

function TaskSection({
  title,
  tasks,
  empty,
  nowSec,
  cancellingId,
  onCancel,
}: {
  title: string;
  tasks: Task[];
  empty: string;
  nowSec: number;
  cancellingId: string | null;
  onCancel: (task: Task) => void;
}) {
  return (
    <section aria-label={title} className="space-y-2">
      <div className="flex items-baseline gap-2">
        <h2 className="font-display text-lg font-semibold text-ink">{title}</h2>
        <span className="text-sm text-ink-faint">{tasks.length}</span>
      </div>
      {tasks.length === 0 ? (
        <p className="text-sm text-ink-faint">{empty}</p>
      ) : (
        <ul className="space-y-2">
          {tasks.map((task) => (
            <TaskRow
              key={task.id}
              task={task}
              nowSec={nowSec}
              cancelling={cancellingId === task.id}
              onCancel={onCancel}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

/** Registre des taches de fond (GET /tasks) : cadence tracker, puis
 * En cours / En attente / Recentes. Interrogation toutes les 2 s tant que
 * l'onglet est visible ; un echec d'actualisation garde les dernieres
 * donnees et le signale discretement. */
export default function TasksPage() {
  const [data, setData] = useState<TasksResponse | null>(null);
  const [pollError, setPollError] = useState<string | null>(null);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [cancellingId, setCancellingId] = useState<string | null>(null);
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);
  const [mediainfo, setMediainfo] = useState<MediainfoScanStatus | null>(null);
  const [mediainfoBusy, setMediainfoBusy] = useState(false);
  const aliveRef = useRef(true);
  // Numerotation des requetes : des interrogations peuvent se chevaucher
  // (reseau lent, actualisation apres annulation) ; une reponse plus
  // ancienne que la derniere appliquee est ignoree (jamais de retour en
  // arriere de l'affichage).
  const requestSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);

  async function refreshMediainfo() {
    try {
      const next = await mediainfoStatus();
      if (aliveRef.current) setMediainfo(next);
    } catch {
      // Analyse de fond indisponible (extension GapScan absente) : pas d'encart.
      if (aliveRef.current) setMediainfo(null);
    }
  }

  async function toggleMediainfo(pause: boolean) {
    setMediainfoBusy(true);
    try {
      const next = await (pause ? pauseMediainfo() : resumeMediainfo());
      if (aliveRef.current) setMediainfo(next);
    } catch (err) {
      if (aliveRef.current) setCancelError(err instanceof Error ? err.message : "Action impossible.");
    } finally {
      if (aliveRef.current) setMediainfoBusy(false);
    }
  }

  async function refresh() {
    refreshMediainfo();
    const seq = ++requestSeqRef.current;
    const isStale = () => !aliveRef.current || seq < appliedSeqRef.current;
    try {
      const next = await getTasks(RECENT_LIMIT);
      if (isStale()) return;
      appliedSeqRef.current = seq;
      setData(next);
      setPollError(null);
    } catch (err) {
      if (isStale()) return;
      appliedSeqRef.current = seq;
      setPollError(err instanceof Error ? err.message : "Erreur inattendue");
    } finally {
      if (aliveRef.current) setNowSec(Date.now() / 1000);
    }
  }

  useEffect(() => {
    aliveRef.current = true;
    refresh();
    const id = window.setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, POLL_MS);
    function onVisibility() {
      if (document.visibilityState === "visible") refresh();
    }
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      aliveRef.current = false;
      window.clearInterval(id);
      document.removeEventListener("visibilitychange", onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleCancel(task: Task) {
    setCancelError(null);
    setCancellingId(task.id);
    try {
      await cancelTask(task.id);
    } catch (err) {
      // 404 (deja terminee) / 409 (non annulable) : on affiche le detail du
      // serveur, la liste rafraichie reflete l'etat reel.
      if (aliveRef.current) setCancelError(err instanceof Error ? err.message : "Annulation impossible.");
    } finally {
      if (aliveRef.current) {
        setCancellingId(null);
        refresh(); // requete plus recente que les interrogations en vol : appliquee
      }
    }
  }

  return (
    <div>
      <PageToolbar title="Tâches" subtitle="Tâches de fond : scans, synchronisations, mises en scène, vérifications." />

      {data && <PacerHeader pacers={data.pacers} nowSec={nowSec} />}
      {mediainfo && <MediainfoPanel status={mediainfo} busy={mediainfoBusy} onToggle={toggleMediainfo} />}

      {cancelError && (
        <InlineBanner>
          <div role="alert" className="flex items-center justify-between gap-3 px-3 py-1.5 text-xs text-crit">
            <span>{cancelError}</span>
            <Button variant="link-muted" className="text-xs" onClick={() => setCancelError(null)}>
              Fermer
            </Button>
          </div>
        </InlineBanner>
      )}

      {pollError && data && (
        <p role="status" className="mb-3 text-xs text-ink-faint">
          Actualisation impossible : {pollError}
        </p>
      )}
      {pollError && !data && (
        <div role="alert" className="rounded-md border border-crit bg-crit-bg px-4 py-3 text-sm text-crit">
          {pollError}
        </div>
      )}
      {!data && !pollError && <p className="text-sm text-ink-faint">Chargement…</p>}

      {data && (
        <div className="space-y-6">
          <TaskSection
            title="En cours"
            tasks={data.active}
            empty="Aucune tâche en cours."
            nowSec={nowSec}
            cancellingId={cancellingId}
            onCancel={handleCancel}
          />
          <TaskSection
            title="En attente"
            tasks={data.queued}
            empty="Aucune tâche en attente."
            nowSec={nowSec}
            cancellingId={cancellingId}
            onCancel={handleCancel}
          />
          <TaskSection
            title="Récentes"
            tasks={data.recent}
            empty="Aucune tâche récente."
            nowSec={nowSec}
            cancellingId={cancellingId}
            onCancel={handleCancel}
          />
        </div>
      )}
    </div>
  );
}
