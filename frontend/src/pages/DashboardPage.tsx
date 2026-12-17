import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { getDashboard, getUploadReady } from "../api/client";
import type {
  DashboardResponse,
  DashboardService,
  DashboardWebhook,
  ServiceState,
  UploadReadyCounts,
  UploadReadyVerdict,
} from "../api/types";
import PageToolbar from "../components/PageToolbar";
import { KIND_LABELS, STATE_BADGE_CLASS, STATE_LABELS } from "../lib/taskLabels";
import { formatBytes } from "../lib/transfer";

const POLL_MS = 30_000;

const DOT_CLASS: Record<ServiceState, string> = {
  ok: "bg-good",
  degraded: "bg-warn",
  error: "bg-crit",
  unconfigured: "bg-line-strong",
};

const STATE_TEXT: Record<ServiceState, string> = {
  ok: "en ligne",
  degraded: "dégradé",
  error: "en erreur",
  unconfigured: "non configuré",
};

const MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."];

function shortDate(iso: string): string {
  const [, m, d] = iso.split("-").map(Number);
  return `${d} ${MONTHS[m - 1]}`;
}

function formatUptime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d} j ${h} h`;
  if (h > 0) return `${h} h ${String(m).padStart(2, "0")} min`;
  return `${m} min`;
}

function formatAge(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `il y a ${s} s`;
  return `il y a ${Math.round(s / 60)} min`;
}

/** "aujourd'hui 03:00", "hier 03:00" ou "9 déc. 03:00". */
function formatWhen(epoch: number, nowSec: number): string {
  const when = new Date(epoch * 1000);
  const now = new Date(nowSec * 1000);
  const hhmm = when.toLocaleTimeString("fr-FR", { hour: "2-digit", minute: "2-digit" });
  const dayDiff = Math.round(
    (new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime() -
      new Date(when.getFullYear(), when.getMonth(), when.getDate()).getTime()) /
      86_400_000,
  );
  if (dayDiff === 0) return `aujourd'hui ${hhmm}`;
  if (dayDiff === 1) return `hier ${hhmm}`;
  return `${when.getDate()} ${MONTHS[when.getMonth()]} ${hhmm}`;
}

function deltaText(current: number, previous: number): string {
  const diff = current - previous;
  if (diff === 0) return "= semaine d'avant";
  return `${diff > 0 ? "+" : "−"}${Math.abs(diff)} vs semaine d'avant`;
}

function Card({ children, className = "" }: { children: React.ReactNode; className?: string }) {
  return <div className={`rounded-lg border border-line bg-surface px-4 py-3 ${className}`}>{children}</div>;
}

function SectionTitle({ children }: { children: React.ReactNode }) {
  return <h2 className="mb-2 font-display text-base font-semibold text-ink">{children}</h2>;
}

function ServiceCard({ service }: { service: DashboardService }) {
  const muted = service.state === "unconfigured";
  return (
    <Card>
      <div className="flex items-center gap-2">
        <span aria-hidden className={`h-2.5 w-2.5 shrink-0 rounded-full ${DOT_CLASS[service.state]}`} />
        <span className="font-semibold text-ink">{service.label}</span>
        <span className="sr-only">: {STATE_TEXT[service.state]}</span>
      </div>
      <p className={`mt-1 text-xs ${muted ? "text-ink-faint" : service.state === "error" ? "text-crit" : "text-ink-dim"}`}>
        {service.detail}
      </p>
    </Card>
  );
}

function Kpi({ label, value, hint, hintClass = "text-ink-dim", children }: {
  label: string;
  value: string;
  hint?: string;
  hintClass?: string;
  children?: React.ReactNode;
}) {
  return (
    <Card>
      <p className="text-xs text-ink-dim">{label}</p>
      <p className="mt-1 font-display text-2xl font-bold text-ink">{value}</p>
      {hint && <p className={`mt-1 text-xs ${hintClass}`}>{hint}</p>}
      {children}
    </Card>
  );
}

const READY_ROWS: { id: UploadReadyVerdict; label: string }[] = [
  { id: "slot_free", label: "Slot libre" },
  { id: "beats_occupant", label: "Bat l'occupant" },
  { id: "coexist", label: "Coexiste" },
];

const READY_MEDIA = {
  movie: { title: "Films", one: "film", many: "films" },
  series: { title: "Séries", one: "série", many: "séries" },
} as const;

function libraryLink(media: "movie" | "series", status: string, conformity: string): string {
  return `/library?media_type=${media}&status=${status}&conformity=${conformity}`;
}

/** Nombre cliquable vers la Bibliotheque filtree ; 0 reste du texte (rien a ouvrir). */
function CountLink({ n, to, label, className = "" }: { n: number; to: string; label: string; className?: string }) {
  if (n === 0) return <span className={`text-ink-faint ${className}`}>0</span>;
  return (
    <Link to={to} aria-label={label} className={`text-accent underline-offset-2 hover:underline ${className}`}>
      {n}
    </Link>
  );
}

/** Titres uploadables cote slot pour un type : total des conformes (le chiffre
 * a traiter), puis le detail par verdict, conformes et non conformes. */
function ReadyCard({ media, counts }: { media: "movie" | "series"; counts: UploadReadyCounts["movie"] }) {
  const words = READY_MEDIA[media];
  const noun = (n: number) => (n > 1 ? words.many : words.one);
  const ready = READY_ROWS.reduce((sum, r) => sum + counts[r.id].conforme, 0);
  const unknown = READY_ROWS.reduce((sum, r) => sum + counts[r.id].inconnu + counts[r.id].partiel, 0);
  return (
    <Card>
      <p className="text-xs text-ink-dim">{words.title}</p>
      <p className="mt-1 font-display text-2xl font-bold">
        {ready === 0 ? (
          <span className="text-ink">0 prêt</span>
        ) : (
          <Link
            to={libraryLink(media, "upload_ready", "conforme")}
            aria-label={`${ready} ${noun(ready)} prêt${ready > 1 ? "s" : ""}`}
            className="text-ink underline-offset-4 hover:text-accent hover:underline"
          >
            {`${ready} prêt${ready > 1 ? "s" : ""}`}
          </Link>
        )}
      </p>
      <table className="mt-2 w-full text-sm">
        <thead>
          <tr className="text-xs text-ink-dim">
            <th scope="col" className="py-1 text-left font-normal">Verdict</th>
            <th scope="col" className="py-1 text-right font-normal">Conformes</th>
            <th scope="col" className="py-1 text-right font-normal">Non conformes</th>
          </tr>
        </thead>
        <tbody>
          {READY_ROWS.map((row) => {
            const ok = counts[row.id].conforme;
            const ko = counts[row.id].non_conforme;
            const verdict = row.label.toLowerCase();
            return (
              <tr key={row.id} className="border-t border-line">
                <th scope="row" className="py-1.5 text-left font-normal text-ink">{row.label}</th>
                <td className="py-1.5 text-right tabular-nums">
                  <CountLink
                    n={ok}
                    to={libraryLink(media, row.id, "conforme")}
                    label={`${ok} ${noun(ok)} ${verdict}, conforme${ok > 1 ? "s" : ""}`}
                    className="font-medium"
                  />
                </td>
                <td className="py-1.5 text-right tabular-nums">
                  <CountLink
                    n={ko}
                    to={libraryLink(media, row.id, "non_conforme")}
                    label={`${ko} ${noun(ko)} ${verdict}, non conforme${ko > 1 ? "s" : ""}`}
                  />
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {unknown > 0 && (
        <Link
          to={libraryLink(media, "upload_ready", "inconnu")}
          className="mt-2 inline-block text-xs text-accent underline-offset-2 hover:underline"
        >
          {`${unknown} ${noun(unknown)} à vérifier (conformité pas encore connue)`}
        </Link>
      )}
    </Card>
  );
}

function SentChart({ days }: { days: DashboardResponse["stats"]["sent_per_day"] }) {
  const max = Math.max(1, ...days.map((d) => d.count));
  const total = days.reduce((sum, d) => sum + d.count, 0);
  const summary = `Envois par jour sur 14 jours : ${total} au total, ${max} au maximum sur une journée.`;
  return (
    <Card className="md:col-span-2">
      <p className="text-xs text-ink-dim">Envois à C411 par jour — 14 jours</p>
      <div role="img" aria-label={summary} className="mt-3 flex h-24 items-end gap-1.5">
        {days.map((d) => (
          <div
            key={d.date}
            title={`${shortDate(d.date)} : ${d.count} envoi${d.count > 1 ? "s" : ""}`}
            className="flex-1 rounded-t-sm bg-accent/85"
            style={{ height: `${(d.count / max) * 100}%`, minHeight: d.count > 0 ? 3 : 0 }}
          />
        ))}
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-ink-faint">
        <span>{days.length > 0 ? shortDate(days[0].date) : ""}</span>
        <span>aujourd'hui</span>
      </div>
    </Card>
  );
}

function StorageCard({ data }: { data: DashboardResponse }) {
  const { storage, tasks } = data;
  const used =
    storage.staging_free !== null && storage.staging_total
      ? ((storage.staging_total - storage.staging_free) / storage.staging_total) * 100
      : null;
  return (
    <Card>
      <p className="text-xs text-ink-dim">Stockage</p>
      <p className="mt-2 text-xs text-ink-dim">Dossier de staging</p>
      {!storage.staging_dir_configured ? (
        <p className="text-sm text-ink-faint">Non configuré</p>
      ) : !storage.staging_dir_exists ? (
        <p className="text-sm text-crit">Dossier introuvable</p>
      ) : storage.staging_free !== null && storage.staging_total !== null ? (
        <>
          <div className="flex items-baseline justify-between">
            <span className="font-semibold text-ink">{formatBytes(storage.staging_free)} libres</span>
            <span className="text-xs text-ink-faint">sur {formatBytes(storage.staging_total)}</span>
          </div>
          <div
            role="meter"
            aria-label="Espace utilisé du dossier de staging"
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(used ?? 0)}
            className="mt-2 h-1.5 overflow-hidden rounded-full bg-surface-2"
          >
            <div
              className={`h-full ${used !== null && used >= 90 ? "bg-crit" : used !== null && used >= 80 ? "bg-warn" : "bg-accent"}`}
              style={{ width: `${used ?? 0}%` }}
            />
          </div>
        </>
      ) : (
        <p className="text-sm text-ink-faint">Espace illisible</p>
      )}
      <p className="mt-3 text-xs text-ink-dim">Base nfogen</p>
      <p className="font-semibold text-ink">{storage.db_bytes !== null ? formatBytes(storage.db_bytes) : "—"}</p>
      <p className="mt-3 text-xs text-ink-dim">En ce moment</p>
      <div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
        <span className={`rounded-full px-2 py-0.5 ${STATE_BADGE_CLASS.running}`}>{tasks.running} en cours</span>
        <span className={`rounded-full px-2 py-0.5 ${STATE_BADGE_CLASS.queued}`}>{tasks.queued} en attente</span>
        <Link to="/taches" className="text-accent underline-offset-2 hover:underline">
          Tâches
        </Link>
      </div>
    </Card>
  );
}

const WEBHOOK_EVENT_LABELS: Record<string, string> = {
  Test: "Test",
  Download: "Import",
  ImportComplete: "Import",
  Rename: "Renommage",
  MovieAdded: "Ajout",
  SeriesAdd: "Ajout",
  MovieFileDelete: "Suppression de fichier",
  EpisodeFileDelete: "Suppression de fichier",
  MovieDelete: "Suppression",
  SeriesDelete: "Suppression",
};

function WebhooksCard({ webhooks, nowSec }: {
  webhooks: NonNullable<DashboardResponse["webhooks"]>;
  nowSec: number;
}) {
  const rows: [string, DashboardWebhook | null][] = [
    ["Radarr", webhooks.radarr],
    ["Sonarr", webhooks.sonarr],
  ];
  return (
    <section aria-label="Webhooks">
      <Card>
        <p className="text-xs text-ink-dim">Webhooks (dernier message reçu)</p>
        <ul className="mt-2 space-y-1 text-sm">
          {rows.map(([name, last]) => (
            <li key={name} className="flex items-center justify-between gap-2">
              <span className="text-ink">{name}</span>
              <span className="text-xs text-ink-dim">
                {last === null
                  ? "Jamais reçu"
                  : `${WEBHOOK_EVENT_LABELS[last.event] ?? last.event} · ${formatRecent(last.at, nowSec)}`}
              </span>
            </li>
          ))}
        </ul>
      </Card>
    </section>
  );
}

/** "il y a N s/min" sous une heure, sinon "aujourd'hui 03:00", "hier ...". */
function formatRecent(epoch: number, nowSec: number): string {
  return nowSec - epoch < 3600 ? formatAge(nowSec - epoch) : formatWhen(epoch, nowSec);
}

/** Tableau de bord d'administration (GET /dashboard) : services, chiffres
 * des 7 derniers jours, stockage, dernieres erreurs. Actualise toutes les
 * 30 s tant que l'onglet est visible ; les verifications reseau sont
 * mises en cache cote serveur (60 s), jamais de requete vers C411. */
export default function DashboardPage() {
  const [data, setData] = useState<DashboardResponse | null>(null);
  // Compte separe : une Bibliotheque indisponible masque seulement la section.
  const [ready, setReady] = useState<UploadReadyCounts | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [nowSec, setNowSec] = useState(() => Date.now() / 1000);
  const aliveRef = useRef(true);
  const requestSeqRef = useRef(0);
  const appliedSeqRef = useRef(0);

  async function refresh() {
    const seq = ++requestSeqRef.current;
    const isStale = () => !aliveRef.current || seq < appliedSeqRef.current;
    try {
      const [next, counts] = await Promise.all([getDashboard(), getUploadReady().catch(() => null)]);
      if (isStale()) return;
      appliedSeqRef.current = seq;
      setData(next);
      setReady(counts);
      setError(null);
    } catch (err) {
      if (isStale()) return;
      appliedSeqRef.current = seq;
      setError(err instanceof Error ? err.message : "Erreur inattendue");
    } finally {
      if (aliveRef.current) setNowSec(Date.now() / 1000);
    }
  }

  useEffect(() => {
    aliveRef.current = true;
    refresh();
    const poll = window.setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, POLL_MS);
    // Horloge de "actualise il y a N s", sans requete.
    const tick = window.setInterval(() => {
      if (aliveRef.current) setNowSec(Date.now() / 1000);
    }, 5000);
    function onVisibility() {
      if (document.visibilityState === "visible") refresh();
    }
    document.addEventListener("visibilitychange", onVisibility);
    return () => {
      aliveRef.current = false;
      window.clearInterval(poll);
      window.clearInterval(tick);
      document.removeEventListener("visibilitychange", onVisibility);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const subtitle = data
    ? `nfogen ${data.version} · en ligne depuis ${formatUptime(data.generated_at - data.started_at)} · actualisé ${formatAge(nowSec - data.generated_at)}`
    : undefined;

  const success = data?.stats.commit_success_7d;
  const successTotal = success ? success.done + success.failed : 0;

  return (
    <div>
      <PageToolbar title="Tableau de bord" subtitle={subtitle} />

      {error && data && (
        <p role="status" className="mb-3 text-xs text-ink-faint">
          Actualisation impossible : {error}
        </p>
      )}
      {error && !data && (
        <div role="alert" className="rounded-md border border-crit bg-crit-bg px-4 py-3 text-sm text-crit">
          {error}
        </div>
      )}
      {!data && !error && <p className="text-sm text-ink-faint">Chargement…</p>}

      {data && (
        <div className="space-y-6">
          <section aria-label="Services">
            <SectionTitle>Services</SectionTitle>
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-3 lg:grid-cols-5">
              {data.services.map((s) => (
                <ServiceCard key={s.id} service={s} />
              ))}
            </div>
          </section>

          {ready && (
            <section aria-label="Prêts pour C411">
              <SectionTitle>Prêts pour C411</SectionTitle>
              <p className="-mt-1 mb-2 text-xs text-ink-dim">
                Slot libre, bat l&apos;occupant ou coexiste, d&apos;après le dernier scan ·{" "}
                <span>
                  {data.stats.gapscan_saved_at !== null
                    ? `dernier scan : ${formatWhen(data.stats.gapscan_saved_at, nowSec)}`
                    : "aucun scan enregistré"}
                </span>
              </p>
              <div className="grid gap-2.5 md:grid-cols-2">
                <ReadyCard media="movie" counts={ready.movie} />
                <ReadyCard media="series" counts={ready.series} />
              </div>
            </section>
          )}

          <section aria-label="7 derniers jours">
            <SectionTitle>7 derniers jours</SectionTitle>
            <div className="grid grid-cols-2 gap-2.5 lg:grid-cols-4">
              <Kpi
                label="Envoyés à C411"
                value={String(data.stats.sent_7d)}
                hint={deltaText(data.stats.sent_7d, data.stats.sent_prev_7d)}
                hintClass={data.stats.sent_7d >= data.stats.sent_prev_7d ? "text-good" : "text-ink-dim"}
              />
              <Kpi label="Mis en scène" value={String(data.stats.committed_7d)} />
              <Kpi
                label="Réussite des mises en scène"
                value={successTotal > 0 ? `${Math.round(((success?.done ?? 0) / successTotal) * 100)} %` : "—"}
                hint={
                  successTotal > 0
                    ? `${success?.failed ?? 0} erreur${(success?.failed ?? 0) > 1 ? "s" : ""} sur ${successTotal}`
                    : "aucune cette semaine"
                }
              />
              <Kpi label="File à seeder" value={String(data.stats.seed_queue)}>
                <Link to="/seed-queue" className="mt-1 inline-block text-xs text-accent underline-offset-2 hover:underline">
                  Voir la file
                </Link>
              </Kpi>
            </div>
            <div className="mt-2.5 grid gap-2.5 md:grid-cols-3">
              <SentChart days={data.stats.sent_per_day} />
              <StorageCard data={data} />
              {data.webhooks && <WebhooksCard webhooks={data.webhooks} nowSec={nowSec} />}
            </div>
          </section>

          <section aria-label="Dernières erreurs">
            <SectionTitle>Dernières erreurs</SectionTitle>
            {data.recent_errors.length === 0 ? (
              <p className="text-sm text-ink-faint">Aucune erreur récente.</p>
            ) : (
              <Card className="py-1">
                <ul>
                  {data.recent_errors.map((e) => (
                    <li key={e.id} className="flex items-baseline gap-3 border-t border-line py-2.5 first:border-t-0">
                      <span className="w-24 shrink-0 text-xs text-ink-faint">
                        {e.finished_at !== null ? formatWhen(e.finished_at, nowSec) : ""}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-baseline gap-x-2">
                          <span className="text-xs text-ink-dim">{KIND_LABELS[e.kind] ?? e.kind}</span>
                          {e.title !== (KIND_LABELS[e.kind] ?? e.kind) && (
                            <span className="break-all font-mono text-xs text-ink">{e.title}</span>
                          )}
                        </div>
                        {e.error && <p className="mt-0.5 break-words text-xs text-ink-dim">{e.error}</p>}
                      </div>
                      <span className={`shrink-0 rounded-full px-2 py-0.5 text-[11px] ${STATE_BADGE_CLASS[e.state]}`}>
                        {STATE_LABELS[e.state]}
                      </span>
                    </li>
                  ))}
                </ul>
                <Link to="/taches" className="mb-2 inline-block text-xs text-accent underline-offset-2 hover:underline">
                  Toutes les tâches
                </Link>
              </Card>
            )}
          </section>
        </div>
      )}
    </div>
  );
}
