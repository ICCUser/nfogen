import { useCallback, useEffect, useState } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { UNAUTHORIZED_EVENT } from "./api/client";
import { type AuthStatus, getAuthStatus } from "./api/settings";
import ErrorBoundary from "./components/ErrorBoundary";
import Sidebar from "./components/Sidebar";
import LoginPage from "./pages/LoginPage";
import DashboardPage from "./pages/DashboardPage";
import GeneratePage from "./pages/GeneratePage";
import LibraryPage from "./pages/LibraryPage";
import ProfilesListPage from "./pages/ProfilesListPage";
import ProfileEditorPage from "./pages/ProfileEditorPage";
import MySeedsPage from "./pages/MySeedsPage";
import SettingsPage from "./pages/SettingsPage";
import TasksPage from "./pages/TasksPage";
import { ProfileProvider } from "./ProfileContext";
import { useProfile } from "./useProfile";

/** Selecteur unique du profil actif, dans l'entete -- remplace un
 * selecteur par page ("je charge un
 * profil, il definit les regles, le reste de l'appli marche pareil"). */
function ProfileSelect() {
  const { profile, setProfile, profiles } = useProfile();
  return (
    <select
      value={profile}
      onChange={(e) => setProfile(e.target.value)}
      aria-label="Profil actif"
      className="rounded-md border border-line-strong bg-surface px-2 py-1.5 text-sm text-ink"
    >
      {Object.keys(profiles).length === 0 && <option value="c411">c411</option>}
      {Object.keys(profiles).map((p) => (
        <option key={p} value={p}>
          {p}
        </option>
      ))}
    </select>
  );
}

/** Mobile-first (voir Sidebar.tsx) : empile Sidebar (barre du bas fixe)
 * au-dessus du contenu par defaut, passe en ligne (rail a gauche) a
 * partir de `md:` (768px, convention Tailwind -- s'applique a partir de
 * ce seuil, pas en dessous). Le padding bas (4rem + zone de securite iOS)
 * reserve la place de la barre du bas fixe sous 768px, retire des `md:`
 * puisque le rail redevient statique.
 * `min-w-0` sur la colonne de contenu : sans lui, un element flex garde
 * `min-width: auto` et s'elargit a la largeur d'un tableau large au lieu
 * de laisser son conteneur `overflow-x-auto` defiler (debordement de
 * toute la page en desktop, audit front 2026-10-14). */
function AppShell({ canLogout, onLoggedOut }: { canLogout: boolean; onLoggedOut: () => void }) {
  return (
    <div className="flex min-h-screen flex-col bg-bg pb-[calc(4rem+env(safe-area-inset-bottom))] font-sans text-ink md:flex-row md:pb-0">
      <Sidebar canLogout={canLogout} onLoggedOut={onLoggedOut} />
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex items-center justify-end border-b border-line bg-surface px-4 py-3">
          <ProfileSelect />
        </header>
        <main className="mx-auto w-full max-w-[1600px] flex-1 px-4 py-6">
          {/* key=pathname : une erreur de rendu sur une page ne doit pas rester
              affichee apres avoir navigue ailleurs -- remonte la limite
              d'erreur (et donc reessaie le rendu) a chaque changement de route. */}
          <ErrorBoundary key={useLocation().pathname}>
            <Routes>
              <Route path="/" element={<GeneratePage />} />
              <Route path="/profils" element={<ProfilesListPage />} />
              <Route path="/profiles/new" element={<ProfileEditorPage mode="create" />} />
              <Route path="/profiles/:name" element={<ProfileEditorPage mode="edit" />} />
              <Route path="/settings" element={<SettingsPage />} />
              <Route path="/library" element={<LibraryPage />} />
              <Route path="/seeds" element={<MySeedsPage />} />
              <Route path="/seed-queue" element={<Navigate to="/seeds" replace />} />
              {/* "/taches" : l'API sert deja GET /tasks (repli SPA masque au rechargement). */}
              <Route path="/taches" element={<TasksPage />} />
              <Route path="/tableau-de-bord" element={<DashboardPage />} />
            </Routes>
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}

/** Garde de l'appli : tant que l'authentification est exigee et que la
 * session n'est pas ouverte (ou que le statut est injoignable), seul l'ecran
 * de connexion s'affiche -- ni rail ni pages. `undefined` = premier chargement,
 * `null` = serveur injoignable. Un 401 sur n'importe quel appel
 * (UNAUTHORIZED_EVENT) recharge le statut. */
export default function App() {
  const [status, setStatus] = useState<AuthStatus | null | undefined>(undefined);

  const refresh = useCallback(() => {
    getAuthStatus().then(setStatus, () => setStatus(null));
  }, []);

  useEffect(() => {
    refresh();
    window.addEventListener(UNAUTHORIZED_EVENT, refresh);
    return () => window.removeEventListener(UNAUTHORIZED_EVENT, refresh);
  }, [refresh]);

  if (status === undefined) return <div className="min-h-screen bg-bg" />;
  if (status === null || (status.authRequired && !status.authenticated)) {
    return <LoginPage key={status === null ? "down" : "up"} status={status} onAuthenticated={refresh} />;
  }
  return (
    <ProfileProvider>
      <AppShell canLogout={status.authRequired && status.authenticated} onLoggedOut={refresh} />
    </ProfileProvider>
  );
}
