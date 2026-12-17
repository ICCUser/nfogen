import { FilePlus, LogOut, FileText, LayoutDashboard, Library, ListChecks, Send, Settings } from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink } from "react-router-dom";
import { getTasks } from "../api/client";
import { logout } from "../api/settings";

/** Rail lateral fixe (icone + libelle) sur desktop, inspire de la suite
 * *arr (Radarr/Sonarr) -- remplace la nav du haut precedente (App.tsx).
 * Mobile-first : les classes de base sont la barre du bas (< 768px), le
 * prefixe `md:` (768px et au-dessus, convention Tailwind) bascule vers le
 * rail lateral. */

// `short` : libelle de la barre du bas (< 768px), ou "À mettre en seed"
// passait sur deux lignes et decalait toute la rangee d'icones (audit
// front 2026-10-14, lot 8). Le nom accessible reste toujours `label`.
// Icone de "Générer" : FilePlus (creer un .nfo) plutot qu'une maison, qui
// contredisait le libelle precis.
const LINKS = [
  { to: "/tableau-de-bord", label: "Tableau de bord", short: "Tableau", icon: LayoutDashboard, end: false },
  { to: "/", label: "Générer", short: "Générer", icon: FilePlus, end: true },
  { to: "/library", label: "Bibliothèque", short: "Biblio", icon: Library, end: false },
  { to: "/seed-queue", label: "À mettre en seed", short: "Seed", icon: Send, end: false },
  // "/taches" et non "/tasks" : la route API GET /tasks masquerait le
  // repli SPA au rechargement (meme precedent que /profils vs /profiles).
  { to: "/taches", label: "Tâches", short: "Tâches", icon: ListChecks, end: false },
  { to: "/profils", label: "Profils", short: "Profils", icon: FileText, end: false },
  { to: "/settings", label: "Réglages", short: "Réglages", icon: Settings, end: false },
] as const;

function linkClass({ isActive }: { isActive: boolean }) {
  return `flex min-w-0 flex-1 flex-col items-center gap-1 px-0.5 py-1.5 text-[11px] md:flex-none transition-colors md:flex-row md:gap-3 md:px-4 md:py-2.5 md:text-sm ${
    isActive
      ? "border-t-2 border-accent bg-surface-2 font-medium text-ink md:border-t-0 md:border-l-2"
      : "text-ink-dim hover:bg-surface-2 hover:text-ink"
  }`;
}

const TASKS_POLL_MS = 5000;

/** Nombre de taches actives + en attente (GET /tasks), rafraichi toutes les
 * 5 s tant que l'onglet est visible. Un echec garde la derniere valeur :
 * un simple compteur ne doit jamais casser la navigation. */
function useTaskCount(): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    let alive = true;
    async function refresh() {
      if (document.visibilityState !== "visible") return;
      try {
        const data = await getTasks(1);
        if (alive) setCount(data.active.length + data.queued.length);
      } catch {
        // best effort -- on garde la derniere valeur connue
      }
    }
    refresh();
    const id = window.setInterval(refresh, TASKS_POLL_MS);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);
  return count;
}

/** `canLogout` : l'authentification est exigee et la session ouverte -- le
 * bouton « Se déconnecter » (rail desktop seulement ; en mobile il reste
 * dans Réglages) apparait alors. `onLoggedOut` recharge le statut. */
export default function Sidebar({
  canLogout = false,
  onLoggedOut,
}: {
  canLogout?: boolean;
  onLoggedOut?: () => void;
}) {
  const taskCount = useTaskCount();
  return (
    <nav
      aria-label="Navigation principale"
      className="fixed inset-x-0 bottom-0 z-40 flex justify-around border-t border-line bg-surface pb-[env(safe-area-inset-bottom)] md:static md:pb-0 md:inset-auto md:h-auto md:w-auto md:shrink-0 md:flex-col md:justify-start md:border-r md:border-t-0"
    >
      <div className="hidden items-center gap-2.5 px-4 py-4 font-display text-lg font-bold text-ink md:flex">
        <img src="/favicon.svg" alt="" width={26} height={26} />
        <span>
          NFOGen<span className="font-mono text-sm text-accent">.nfo</span>
        </span>
      </div>
      {LINKS.map(({ to, label, short, icon: Icon, end }) => (
        <NavLink
          key={to}
          to={to}
          end={end}
          aria-label={to === "/taches" && taskCount > 0 ? `${label} (${taskCount} en cours ou en attente)` : label}
          className={linkClass}
        >
          <span className="relative inline-flex">
            <Icon size={18} aria-hidden="true" />
            {to === "/taches" && taskCount > 0 && (
              <span
                data-testid="tasks-count"
                aria-hidden="true"
                className="absolute -top-1.5 -right-2.5 min-w-4 rounded-full bg-accent px-1 text-center text-[10px] font-medium leading-4 text-surface md:hidden"
              >
                {taskCount}
              </span>
            )}
          </span>
          <span className="whitespace-nowrap md:hidden">{short}</span>
          <span className="hidden md:inline">{label}</span>
          {to === "/taches" && taskCount > 0 && (
            <span
              aria-hidden="true"
              className="ml-auto hidden rounded-full bg-accent px-1.5 text-xs font-medium text-surface md:inline"
            >
              {taskCount}
            </span>
          )}
        </NavLink>
      ))}
      {canLogout && (
        <button
          type="button"
          onClick={async () => {
            try {
              await logout();
            } finally {
              onLoggedOut?.();
            }
          }}
          className="mt-auto hidden items-center gap-3 px-4 py-2.5 text-sm text-ink-dim transition-colors hover:bg-surface-2 hover:text-ink md:flex"
        >
          <LogOut size={18} aria-hidden="true" />
          Se déconnecter
        </button>
      )}
    </nav>
  );
}
