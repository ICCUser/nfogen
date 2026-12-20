import { useEffect, useState } from "react";
import {
  type ColumnDef,
  type SortingState,
  useTable,
} from "@tanstack/react-table";
import { type SortingTableFeatures, sortingTableFeatures } from "../lib/tableFeatures";
import SortableHeader from "../components/SortableHeader";
import {
  getStagedTitles, recheckStaged, removeStaged, replaceStagedWithC411, seedAllStaged, seedStaged, seedStatus,
} from "../api/client";
import { ApiError } from "../api/types";
import type { SeedingTorrent, StagedOverview, StagedTitle } from "../api/types";
import { formatBytes } from "../format";
import Button from "../components/Button";

function formatDate(epochSeconds: number): string {
  return new Date(epochSeconds * 1000).toLocaleString("fr-FR");
}

function errorMessage(e: unknown, fallback: string): string {
  return e instanceof ApiError || e instanceof Error ? e.message : fallback;
}

function C411Badge({ onC411 }: { onC411: boolean | null }) {
  if (onC411 === null) return null;
  return onC411 ? (
    <span className="rounded bg-good-bg px-2 py-0.5 text-xs font-medium text-good">En ligne sur C411</span>
  ) : (
    <span className="rounded bg-surface-2 px-2 py-0.5 text-xs font-medium text-ink-dim">Pas encore en ligne</span>
  );
}

function formatSpeed(bytesPerSecond: number): string {
  if (bytesPerSecond <= 0) return "—";
  return `${formatBytes(bytesPerSecond)}/s`;
}

/** Tri par defaut : Envoi decroissant, pour que le polling live fasse
 * ressortir naturellement qui envoie actuellement en haut du tableau
 *. Tri 100% client (pas de pagination,
 * la liste qBittorrent est deja complete en un appel). */
const SEED_STATUS_COLUMNS: ColumnDef<SortingTableFeatures, SeedingTorrent>[] = [
  { id: "name", header: "Nom", accessorKey: "name" },
  { id: "size", header: "Taille", accessorKey: "size" },
  { id: "progress", header: "Progression", accessorKey: "progress" },
  { id: "ratio", header: "Ratio", accessorKey: "ratio" },
  { id: "state", header: "État", accessorKey: "state" },
  { id: "upspeed", header: "Envoi", accessorKey: "upspeed" },
];

/** Page "Mes seeds" : les titres mis en scene par nfogen (un .torrent cree
 * dans le dossier de mise en scene), a seeder ou deja en seed, puis ce qui
 * tourne sur qBittorrent. Seeder ajoute le .torrent en pause, attend une
 * verification a 100 % et seulement alors le lance (tache "Mise en seed"). */
export default function MySeedsPage() {
  const [overview, setOverview] = useState<StagedOverview | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [torrents, setTorrents] = useState<SeedingTorrent[] | null>(null);
  const [seedStatusError, setSeedStatusError] = useState<string | null>(null);
  const [sorting, setSorting] = useState<SortingState>([{ id: "upspeed", desc: true }]);

  const seedStatusTable = useTable({
    features: sortingTableFeatures,
    data: torrents ?? [],
    columns: SEED_STATUS_COLUMNS,
    state: { sorting },
    onSortingChange: setSorting,
    enableMultiSort: false,
  });

  async function load() {
    try {
      setOverview(await getStagedTitles());
      setLoadError(null);
    } catch (e) {
      setLoadError(errorMessage(e, "Titres mis en scène indisponibles."));
    }
  }

  async function loadSeedStatus() {
    try {
      setTorrents(await seedStatus());
      setSeedStatusError(null);
    } catch (e) {
      setTorrents(null);
      setSeedStatusError(errorMessage(e, "État du client de seed indisponible."));
    }
  }

  useEffect(() => {
    // oxlint-disable-next-line react/set-state-in-effect -- chargement asynchrone : tout setState a lieu apres un await (faux positif de la regle)
    load();
    // oxlint-disable-next-line react/set-state-in-effect -- chargement asynchrone : tout setState a lieu apres un await (faux positif de la regle)
    loadSeedStatus();
    // Le tableau qBittorrent suit en direct ; les titres mis en scene se
    // rechargent moins souvent (une mise en seed prend du temps).
    const live = window.setInterval(loadSeedStatus, 4000);
    const staged = window.setInterval(load, 15000);
    return () => {
      window.clearInterval(live);
      window.clearInterval(staged);
    };
  }, []);

  async function run(key: string, action: () => Promise<unknown>, fallback: string) {
    setBusy(key);
    setActionError(null);
    try {
      await action();
      await load();
    } catch (e) {
      setActionError(errorMessage(e, fallback));
    } finally {
      setBusy(null);
    }
  }

  const toSeed = overview?.items.filter((i) => i.state === "to_seed") ?? [];
  const seeding = overview?.items.filter((i) => i.state === "seeding") ?? [];

  function blockActions(item: StagedTitle) {
    if (!item.block || item.infohash === null) return null;
    const infohash = item.infohash;
    const replace = item.block.kind === "on_tracker";
    function confirmAndRun() {
      const question = replace
        ? `Seeder le torrent C411 ${item.block?.c411_name ?? ""} à la place ? Notre torrent et nos fichiers `
          + "de mise en scène seront supprimés une fois le seed lancé ; ton média n'est pas touché."
        : "Retirer ce titre ? Son torrent et ses fichiers de mise en scène seront supprimés ; "
          + "ton média n'est pas touché.";
      if (!window.confirm(question)) return;
      if (replace) run(infohash, () => replaceStagedWithC411(infohash), "Remplacement impossible.");
      else run(infohash, () => removeStaged(infohash), "Retrait impossible.");
    }
    return (
      <Button onClick={confirmAndRun} disabled={busy !== null}>
        {replace ? "Remplacer par le torrent C411" : "Retirer"}
      </Button>
    );
  }

  function seedLine(item: StagedTitle) {
    if (item.seeded_at === null) return null;
    return (
      <span className="text-xs text-ink-faint">
        {item.auto ? "seedé automatiquement le " : "seedé le "}
        {formatDate(item.seeded_at)}
      </span>
    );
  }

  return (
    <div className="space-y-4">
      <div>
        <h1 className="font-display text-xl font-semibold text-ink">Mes seeds</h1>
        <p className="text-sm text-ink-dim">
          Les titres mis en scène par nfogen, à seeder ou déjà en seed dans qBittorrent.
        </p>
      </div>

      {loadError && (
        <div role="alert" className="rounded-md border border-crit bg-crit-bg px-4 py-3 text-sm text-crit">{loadError}</div>
      )}
      {overview?.qbittorrent_error && (
        <div role="alert" className="rounded-md border border-crit bg-crit-bg px-4 py-3 text-sm text-crit">
          {overview.qbittorrent_error}
        </div>
      )}
      {actionError && (
        <div role="alert" className="rounded-md border border-crit bg-crit-bg px-4 py-3 text-sm text-crit">{actionError}</div>
      )}

      <section className="space-y-2">
        <div className="flex items-center justify-between gap-3">
          <h2 className="font-display text-lg font-semibold text-ink">À seeder</h2>
          {toSeed.some((i) => i.infohash !== null) && (
            <Button
              variant="primary"
              disabled={busy !== null}
              onClick={() => run("all", seedAllStaged, "Mise en seed impossible.")}
            >
              Tout seeder
            </Button>
          )}
        </div>
        <p className="text-sm text-ink-dim">En seed avant l'upload : C411 l'exige à la soumission</p>
        {overview === null && !loadError && <p className="text-sm text-ink-faint">Chargement…</p>}
        {overview !== null && toSeed.length === 0 && (
          <p className="text-sm text-ink-faint">Aucun titre mis en scène à seeder.</p>
        )}
        {toSeed.length > 0 && (
          <ul className="space-y-2">
            {toSeed.map((item) => (
              <li
                key={item.infohash ?? item.release_name}
                className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-line bg-surface p-3"
              >
                <div className="min-w-0 space-y-0.5">
                  <p className="break-all font-mono text-sm font-medium text-ink">{item.release_name}</p>
                  <p className="text-xs text-ink-faint">Mis en scène le {formatDate(item.staged_at)}</p>
                  {item.error && <p className="text-xs text-crit">{item.error}</p>}
                  {!item.error && item.reason && <p className="text-xs text-warn">{item.reason}</p>}
                  {item.block && <p className="text-xs text-warn">{item.block.message}</p>}
                </div>
                {item.block ? blockActions(item) : item.infohash !== null && (
                  item.job_id ? (
                    <span className="text-xs text-ink-dim">Mise en seed en cours…</span>
                  ) : (
                    <Button
                      onClick={() => run(item.infohash!, () => seedStaged(item.infohash!), "Mise en seed impossible.")}
                      disabled={busy !== null}
                    >
                      Seeder
                    </Button>
                  )
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="space-y-2 pt-2">
        <div className="flex items-center justify-between gap-3">
          <h2 className="font-display text-lg font-semibold text-ink">En seed</h2>
          {seeding.length > 0 && (
            <Button disabled={busy !== null} onClick={() => run("recheck", recheckStaged, "Vérification impossible.")}>
              Revérifier
            </Button>
          )}
        </div>

        {seeding.length > 0 && (
          <ul className="space-y-2">
            {seeding.map((item) => (
              <li
                key={item.infohash ?? item.release_name}
                className="flex flex-wrap items-center gap-3 rounded-md border border-line bg-surface p-3"
              >
                <div className="min-w-0 flex-1 space-y-0.5">
                  <p className="break-all font-mono text-sm text-ink">{item.release_name}</p>
                  {item.block && <p className="text-xs text-warn">{item.block.message}</p>}
                </div>
                <C411Badge onC411={item.on_c411} />
                {seedLine(item)}
                {blockActions(item)}
              </li>
            ))}
          </ul>
        )}

        {seedStatusError && (
          <div role="alert" className="rounded-md border border-crit bg-crit-bg px-4 py-3 text-sm text-crit">
            {seedStatusError}
          </div>
        )}
        {torrents === null && !seedStatusError && <p className="text-sm text-ink-faint">Chargement…</p>}
        {torrents !== null && torrents.length === 0 && (
          <p className="text-sm text-ink-faint">Aucun torrent en seed actuellement.</p>
        )}
        {torrents !== null && torrents.length > 0 && (
          <div className="overflow-x-auto rounded-md border border-line">
            <table className="w-full text-left text-sm">
              <thead className="bg-surface-2 text-xs uppercase text-ink-dim">
                {seedStatusTable.getHeaderGroups().map((headerGroup) => (
                  <tr key={headerGroup.id}>
                    {headerGroup.headers.map((header) => (
                      <SortableHeader key={header.id} header={header} className="px-3 py-2" />
                    ))}
                  </tr>
                ))}
              </thead>
              <tbody>
                {seedStatusTable.getRowModel().rows.map((row) => {
                  const torrent = row.original;
                  return (
                    <tr key={row.id} className="border-t border-line">
                      <td className="px-3 py-2 font-mono text-ink">{torrent.name}</td>
                      <td className="px-3 py-2 text-ink-dim">{formatBytes(torrent.size)}</td>
                      <td className="px-3 py-2 text-ink-dim">{(torrent.progress * 100).toFixed(0)}%</td>
                      <td className="px-3 py-2 text-ink-dim">{torrent.ratio.toFixed(2)}</td>
                      <td className="px-3 py-2 text-ink-dim">{torrent.state}</td>
                      <td className="px-3 py-2 text-ink-dim">{formatSpeed(torrent.upspeed)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
