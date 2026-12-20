# Changelog

Format basé sur [Keep a Changelog](https://keepachangelog.com/fr/1.1.0/),
versionnage [SemVer](https://semver.org/lang/fr/) (`MAJOR.MINOR.PATCH`).

`v0.1.0` (2026-06-28) avait été taggé une seule fois puis jamais tenu à
jour (70 commits sans version ni changelog derrière) — `2.0.0` marque le
vrai début du suivi de version, pas une continuité directe de `0.1.0`.

## [Non publié]

### Ajouté

- Case « Exclusif » à côté de « Uploader directement » : le torrent est
  marqué exclusif à C411. Ne concerne que l'upload direct ; pour un
  brouillon, l'exclusivité se coche sur le site au moment de le finaliser.
- L'aperçu d'upload signale tout de suite ce qui empêchera l'envoi au
  tracker (clé API absente, catégorie non configurée pour ce type de
  média), avant de lancer la mise en scène et le hachage du `.torrent`.

### Modifié

- Un brouillon dont la description dépasse 10 000 caractères est refusé
  avant l'envoi : C411 la tronque sans prévenir au-delà. Limite réglable
  par profil (`tracker.upload.draft_description_max_chars`).
- La vérification approfondie du fichier compte les images décodées et les
  compare à celles annoncées par le conteneur : un fichier coupé est
  détecté même quand il ne manque que quelques secondes.
- La vérification approfondie rapporte tous les problèmes du fichier, plus
  seulement le premier. Les défauts d'horodatage (multiplexage) deviennent
  des avertissements et ne bloquent plus l'upload direct ; les messages
  répétés sont regroupés.

### Corrigé

- Un fichier tronqué pouvait passer la vérification approfondie : ffmpeg
  signale « File ended prematurely » mais se termine sans code d'erreur,
  et ce message était ignoré.

## [3.4.1] - 2026-12-20

### Corrigé

- « Mes seeds » retrouve aussi par son nom (titre et année, ou titre et
  saison) un titre mis en scène sans historique, pour signaler s'il est
  envoyable. Une seule correspondance exacte, sinon rien n'est affiché.

## [3.4.0] - 2026-12-20

### Ajouté

- Cross-seed d'une release déjà sur C411 avec ton propre fichier : bouton
  « Cross-seed » dans la Bibliothèque pour les titres « Déjà sur C411 ». Le
  torrent C411 est téléchargé, ton fichier est lié sous ses noms exacts dans
  le dossier de mise en scène (aucun espace disque en plus, la médiathèque
  n'est jamais renommée), puis vérifié et lancé.
- « Mes seeds » signale les titres qui ne partiront pas sur C411 (doublon
  exact, slot battu ou absent, marqueur HDLight faux) et propose
  « Remplacer par le torrent C411 » ou « Retirer » (torrent retiré de
  qBittorrent, fichiers de mise en scène supprimés, média intact).

### Modifié

- La mise en scène refuse un titre déjà sur C411 (même fichier à l'octet
  près), un slot battu ou sans slot, et un nom dont le marqueur
  HDLight/4KLight ne correspond pas au débit. Les contrôles sont refaits au
  moment de confirmer, mise en scène automatique comprise.
- Le nom proposé ajoute ou retire tout seul HDLight/4KLight selon le débit
  vidéo réel, avec une note qui explique la correction.
- « Tout seeder » et le seed automatique ignorent les titres non envoyables.

## [3.3.1] - 2026-12-20

### Corrigé

- Mise en seed avec qBittorrent 5 : le torrent est bien ajouté à l'arrêt
  (`stopped`), relancé par `/torrents/start`, et les états de la v5
  (`stoppedUP`, `stalledUP`…) sont reconnus. Avant, chaque mise en seed
  finissait en « Vérification qBittorrent trop longue » alors que le
  torrent tournait. Les titres concernés repassent « en seed » tout seuls.

## [3.3.0] - 2026-12-19

### Ajouté

- Page « Mes seeds » : les titres mis en scène, à seeder ou en seed. « Seeder »
  ajoute le `.torrent` en pause à qBittorrent, attend une vérification à
  100 % puis le lance ; sinon le torrent reste en pause avec la raison.
  Les titres en seed indiquent s'ils sont en ligne sur C411.
- Seed automatique de chaque titre dès sa mise en scène (Réglages, section
  qBittorrent, désactivé par défaut), avec une passe de rattrapage toutes
  les 30 minutes.
- Bibliothèque : statut « Déjà sur C411 » pour un fichier local de même
  taille exacte qu'une release du tracker ; il remplace le verdict de slot.
- Reupload depuis Radarr/Sonarr : le fichier mis en scène garde son nom
  d'origine quand il est connu.
- UNRATED et 3D reconnues comme versions spéciales.
- Conformité : seuils de débit HDLight (1080p) et 4KLight (2160p) par codec.

### Modifié

- Pied de page de la présentation : lien vers le dépôt du projet.
- Tableau de bord : la carte « À seeder » compte les titres mis en scène à
  seeder et ouvre « Mes seeds ».

### Retiré

- Ajout manuel d'un `.torrent` re-signé (`GET /gapscan/seed-queue`,
  `POST /gapscan/seed-queue/add`) ; `/seed-queue` redirige vers `/seeds`.

## [3.2.0] - 2026-12-18

### Ajouté

- Tableau de bord : section « Prêts pour C411 », films et séries, avec
  les titres en slot libre, qui battent l'occupant ou qui coexistent,
  conformes ou non. Chaque nombre ouvre la Bibliothèque filtrée sur ces
  titres. Elle remplace la carte « À uploader ».
- Bibliothèque : statut « Uploadables » (les trois verdicts ensemble), et
  filtres type, statut et conformité repris dans l'adresse de la page.

## [3.1.0] - 2026-12-18

### Ajouté

- Clés API nommées : création et révocation dans Réglages → Clés API (code
  TOTP frais requis), clé montrée une seule fois, stockage en SHA-256
  (`NFOGEN_API_KEYS_FILE`, défaut `api_keys.json` à côté du fichier des
  comptes), dernière utilisation affichée. Utilisables en
  `Authorization: Bearer` avec les accès de `NFOGEN_API_TOKEN` (désormais
  déconseillé), sauf sur la connexion, `/accounts*`, `/account/*` et
  `/api-keys*`. Supprimer un compte révoque ses clés.

## [3.0.0] - 2026-12-18

### Ajouté

- Logo NFOGen.nfo : favicon, icône mobile, titre d'onglet et marque dans
  la barre latérale.
- 5 thèmes de couleur, chacun en clair, sombre ou suivant le système,
  choisis en direct dans Réglages et mémorisés dans le navigateur.
- Connexion web par compte nommé avec TOTP obligatoire : identifiant et mot
  de passe, puis code de l'application d'authentification ; enrôlement
  forcé au premier passage avec 8 codes de secours. Réglages : état TOTP
  par compte, réinitialisation du TOTP d'un compte et régénération de ses
  codes de secours (code TOTP frais demandé). CLI serveur :
  `nfogen accounts create <identifiant>` et
  `nfogen accounts reset-totp <identifiant>` (ne révoque pas les sessions
  ouvertes : redémarrer nfogen).

### Rupture

- Plus de connexion web par token : `NFOGEN_API_TOKEN` ne sert plus qu'aux
  appels automatiques (`Authorization: Bearer`). Pour une instance qui se
  connectait par token, créer d'abord un compte avec
  `nfogen accounts create <identifiant>`.
- `/accounts*` n'accepte plus que les sessions de compte (plus le token).
- `GET /accounts` renvoie des objets `{username, totp_enabled}` au lieu de
  chaînes.
- `GET /auth/status` n'a plus `token_login_enabled` et ajoute `username`.
- Anti-bruteforce : 5 échecs -> 30 s, compté par compte sur les étapes mot
  de passe et TOTP ; un mot de passe correct seul ne remet pas le compteur
  à zéro.

### Modifié

- L'analyse MediaInfo de fond ne relit plus un fichier en entier quand
  l'analyse rapide ne donne pas le débit vidéo : le fichier reste marqué
  « partiel » et la conformité C411 encadre ce débit avec le débit total
  du fichier (refus si le total est déjà sous le minimum, « non vérifié »
  si l'encadrement ne tranche pas). « Analyser » et la mise en scène d'un
  upload font toujours l'analyse complète. Sur un partage réseau lent, la
  file de fond avance plusieurs fois plus vite.

### Sécurité

- Vite 8.3.4 -> 8.4.4 (GHSA-p4f5-76q4-ffq7 : exécution de code à distance
  via le serveur de développement exposé au réseau ; outil de dev
  seulement, l'instance en service n'était pas concernée).

## [2.4.0] - 2026-12-12

### Corrigé

- Les demandes « Analyser » sont gardées en base : un redémarrage du service
  ne les efface plus. L'analyse MediaInfo de fond ne relit plus chaque fichier
  une deuxième fois pour le texte du .nfo, produit seulement à la préparation
  d'un upload : environ deux fois plus rapide sur un partage réseau.
- Slots C411 : une release déjà sur C411 sous un autre nom (même groupe,
  même résolution, même source, par exemple un « WEB x264 » devenu « WEBRip »)
  est désormais « Battu » au lieu de « Slot libre ». « AD » (audiodescription)
  n'est plus lu comme une édition spéciale. Une saison connue par son seul
  titre est jugée d'après le nom de ses fichiers d'épisode, jamais d'après la
  seule qualité Sonarr/Radarr (« Non vérifié » si le nom ne dit rien).

- Le service pouvait perdre l'accès à sa base (« disk I/O error », configuration
  affichée vide) quand un autre programme ouvrait puis refermait `nfogen.db`
  pendant qu'il tournait : chaque nouvelle connexion lui faisait perdre ses
  verrous sur le fichier. Aucune donnée n'était perdue ; un redémarrage du
  service suffisait.

### Ajouté

- Slots C411 : le statut de la Bibliothèque devient le verdict de slot
  (Slot libre, Bat l'occupant, Coexistence possible, Battu, Aucun slot),
  avec le code du slot et la raison au survol et un badge « Principal ».
  Les 28 slots, les ordres de source par profil, les coexistences, la
  règle de poids des WEBRip et les éditions spéciales sont déclarés dans
  `video.slots` du `rules.json` du profil C411. Le tableau de bord compte
  les titres « À uploader » ; l'aperçu d'upload avertit quand le slot est
  déjà mieux occupé.
- Conformité aux règles techniques C411 : colonne « C411 » et filtre dans
  la Bibliothèque (Conforme, Non conforme, n/total pour une saison
  partiellement vérifiée, Pas encore vérifié), raisons au survol. L'aperçu
  d'upload bloque un groupe non conforme et l'envoi le refuse côté serveur.
  Règles déclarées dans `video.conformity` du `rules.json` du profil C411,
  vérifiées sur des faits techniques gardés avec chaque analyse MediaInfo
  (recalculés depuis l'analyse en base pour les fichiers déjà analysés).
- Webhook Radarr/Sonarr (`POST /webhooks/radarr`, `/webhooks/sonarr`) : un
  import, un renommage, un ajout ou une suppression déclenche une synchro
  Bibliothèque regroupée (une par rafale) et place les fichiers importés en
  tête de l'analyse MediaInfo. Authentification par mot de passe dédié
  (`NFOGEN_WEBHOOK_SECRET`, généré par `scripts/install.sh`). Le tableau de
  bord affiche le dernier message reçu par source.
- Cache des analyses MediaInfo (table `mediainfo_cache` de `nfogen.db`) :
  l'aperçu, la mise en scène et l'envoi ne relancent plus MediaInfo sur un
  fichier déjà analysé (même nom, taille et date). Un fichier mis en scène
  reprend l'analyse de sa source. Sortie identique à une analyse directe.
- Analyse MediaInfo de toute la bibliothèque en tâche de fond, un fichier à
  la fois, plus récents d'abord. Elle se met en pause d'elle-même pendant un
  aperçu, une mise en scène, une vérification d'intégrité ou une
  correspondance seed. Après le premier passage, seuls les fichiers ajoutés
  ou remplacés dans Radarr/Sonarr sont analysés.
- Bibliothèque : colonne « MediaInfo » (Analysé, En attente, À refaire,
  Erreur, ou « 8/10 » pour une saison commencée), filtre « Analyse
  MediaInfo », et bouton « Analyser » sur la sélection (analyse prioritaire
  et forcée).
- Tâches : encart « Analyse MediaInfo » avec le fichier en cours et un
  bouton « Mettre en pause » / « Reprendre » (pause mémorisée).
- API : `GET /gapscan/library?mediainfo=…`, `POST /gapscan/mediainfo/analyze`,
  `GET /gapscan/mediainfo/status`, `POST /gapscan/mediainfo/pause` et
  `/resume`.

### Sécurité

- Le fichier des comptes nommés (`NFOGEN_ACCOUNTS_FILE`, hachages de mots
  de passe) est écrit en `0600` et de façon atomique ; `install.sh` corrige
  aussi les droits d'un fichier existant.
- `install.sh` rend le code installé (`/opt/nfogen`) propriété de root et
  en lecture seule pour le compte de service, une fois le venv et le
  frontend construits. Les tests et fichiers d'éditeur/CI ne sont plus
  copiés.

### Documentation

- README : rôle du clone et des dossiers installés, et recalage d'un clone
  antérieur à la réécriture de l'historique du 2026-12-12.

## [2.3.0] - 2026-12-10

### Ajouté

- **Page « Tâches »** (`/taches`, entrée de la barre latérale avec un
  compteur) : prévisualisation, mise en scène, vérification d'intégrité,
  correspondance seed, scan GapScan et
  synchronisation de la Bibliothèque y sont listés avec leur état
  (en attente, en cours, terminée, erreur, annulée, interrompue, non
  conforme). Toutes ces tâches peuvent être annulées depuis la page
  (prévisualisations et correspondances seed comprises), sauf le scan
  GapScan et la synchro Bibliothèque, visibles mais pas annulables d'ici. API : `GET /tasks` et `POST /tasks/{id}/cancel`
  (protégées par le token comme `/gapscan/*`).
- **Tableau de bord** (`/tableau-de-bord`, première entrée de la
  navigation ; API `GET /dashboard`, protégée par le token) :
  - état de Radarr, Sonarr, qBittorrent, C411 et TMDB ;
  - envois et mises en scène des 7 derniers jours, avec le taux de
    réussite des mises en scène et l'écart avec la semaine d'avant ;
  - titres manquants du dernier scan GapScan et file à seeder ;
  - envois par jour sur 14 jours ;
  - espace libre du dossier de staging, taille de la base, tâches en cours
    et 5 dernières erreurs.

  Les vérifications réseau sont faites en parallèle (5 s max chacune) et
  gardées 60 s en cache. C411 n'est jamais interrogé : son état vient du
  régulateur de requêtes. Les erreurs sont résumées sans URL ni clé.
- **Débit et temps restant pendant la mise en scène** : quand le média est
  copié vers le dossier de staging, la progression affiche aussi les
  tailles, le débit lissé sur quelques secondes et le temps restant
  (`42 % · 1,2 Go / 2,8 Go · 85,0 Mo/s · reste ~20 s`), dans le bandeau des
  transferts, le panneau de mise en scène et la page Tâches. Champ
  `transfer` dans `GET /gapscan/commit-jobs/{id}` et `GET /tasks` (tâches
  actives seulement, jamais enregistré en base). Un lien dur, instantané,
  n'affiche que les tailles.
- **Historique persistant** : les tâches sont enregistrées dans la base
  SQLite (table `tasks`, migration automatique au démarrage). Une tâche en
  cours ou en attente au moment d'un redémarrage apparaît « interrompue »
  (elle n'est pas reprise). Purge de l'historique : 30 jours, 500 lignes
  au plus. Les textes d'erreur conservés sont débarrassés des clés API et
  passkeys.
- **File d'attente** : une seule mise en scène et une seule vérification
  d'intégrité à la fois (chacune sa file) ; les suivantes restent « en
  attente » jusqu'à leur tour.

### Modifié

- **Cadence C411 partagée et adaptative** : un seul régulateur de requêtes
  par profil de tracker, commun au scan, à l'envoi et aux brouillons. Il
  garde l'intervalle de base d'avant (4,5 s par défaut pour c411, ajustable par
  `NFOGEN_C411_MIN_INTERVAL_SECONDS`), ralentit sur un 429 ou une
  erreur 5xx puis récupère progressivement. Une requête interactive
  (envoi, brouillon) qui n'obtient pas de créneau en 30 s reçoit un HTTP
  503 « tracker occupé ».
- La version affichée par l'API (`/docs`, tableau de bord) est maintenant
  la vraie version de nfogen ; elle restait à 0.1.0.
- Barre de navigation du bas sur téléphone : libellé court « Biblio »,
  pour que les sept entrées tiennent sur un écran de 375 px.
- Aucune nouvelle variable d'environnement ni nouvelle dépendance.

### Sécurité

- Une clé TMDB au format « jeton de lecture » (v4, `eyJ…`) est maintenant
  envoyée en en-tête `Authorization: Bearer`. TMDB la refusait (HTTP 401)
  quand elle était passée dans l'adresse : les synopsis, pays et notes
  TMDB ne remontaient plus. Les clés v3 classiques ne changent pas.
  La clé n'apparaît plus dans les messages d'erreur TMDB.
- Les lignes de journal « HTTP Request » de la bibliothèque httpx ne sont
  plus écrites. Elles contenaient l'URL complète des requêtes, donc la clé
  Torznab/C411 (`?apikey=`) et la clé TMDB (`?api_key=`). Ces journaux
  restent filtrés au niveau WARNING, quel que soit `NFOGEN_LOG_LEVEL`.

## [2.2.0] - 2026-12-10

### Modifié

- **Stockage SQLite** : la configuration GapScan, les résultats du dernier
  scan, l'inventaire de la Bibliothèque et l'historique d'upload vivent
  désormais dans une seule base `nfogen.db`, dans `NFOGEN_DATA_DIR` (par
  défaut `~/.local/share/nfogen`, ou `%LOCALAPPDATA%\nfogen` sous Windows ;
  `/var/lib/nfogen` avec `install.sh`, `/data` dans l'image Docker). Le
  dossier de mise en scène par défaut devient `<NFOGEN_DATA_DIR>/staging`.
  Les profils (dossiers) et les comptes nommés (JSON) restent hors de la
  base ; les sessions restent en mémoire. Aucune rupture d'API HTTP.
- **Import unique** : au premier démarrage, les anciens fichiers désignés
  par `NFOGEN_GAPSCAN_CONFIG_FILE`, `NFOGEN_GAPSCAN_RESULTS_FILE`,
  `NFOGEN_LIBRARY_INVENTORY_FILE` et `NFOGEN_UPLOAD_HISTORY_FILE` sont
  importés puis renommés `<nom>.imported` (jamais supprimés ; un fichier
  corrompu est ignoré et conservé tel quel). Ces quatre variables sont
  désormais « import uniquement ».
- `install.sh` ajoute `NFOGEN_DATA_DIR` à `nfogen.env` (si absent) et
  n'ajoute plus les variables `*_FILE` ni le pré-remplissage de
  `staging_dir`. Sur une installation existante, les anciennes lignes
  `*_FILE` du fichier d'environnement sont **laissées en place** : elles
  servent à l'import unique et peuvent être retirées ensuite.
- Image Docker : `NFOGEN_DATA_DIR=/data` et `VOLUME /data` (monter par
  exemple `-v nfogen-data:/data`).
- Frontend : les textes des Réglages et de la Bibliothèque ne présentent
  plus `NFOGEN_GAPSCAN_CONFIG_FILE` comme requis.

### Performances

- Sur 5 000 résultats/éléments et 2 000 entrées d'historique : enregistrer
  2 000 titres dans l'historique passe de 18,5 s à 145 ms, 2 000
  vérifications « déjà traité » de 3,9 s à 12 ms. Les enregistrements
  complets de 5 000 résultats ou éléments d'inventaire sont plus lents
  (98 -> 203 ms, 67 -> 158 ms), `GET /gapscan/library` aussi (84 -> 98 ms).

### Mise à jour et retour arrière

- Sauvegarder `nfogen.db` avant chaque mise à jour.
- Retour arrière vers 2.1.x : arrêter le service, réinstaller 2.1.x,
  renommer chaque `<nom>.json.imported` en `<nom>.json` (les variables
  `*_FILE` sont toujours dans l'environnement), puis redémarrer. Les
  données enregistrées après la mise à jour vivent uniquement dans
  `nfogen.db` et ne sont pas reportées dans les fichiers JSON.
- Avant de remonter en 2.2.0 après un retour arrière, déplacer `nfogen.db`
  (ainsi que `nfogen.db-wal` et `nfogen.db-shm`) : l'import s'exécute alors
  de nouveau avec les données écrites sous 2.1.x. Sinon la base, déjà
  remplie, fait ignorer les fichiers JSON (une ligne de journal le signale).
- Un import qui a échoué (fichier verrouillé, par exemple) n'est retenté
  qu'au redémarrage suivant.

## [2.1.0] - 2026-09-09

### Modifié

- **"Préparer l'upload"/"Préparer le pack" en fenêtre modale**
  ("c'est étonnamant pas logique de tous mettre
  en bas de la page") : `UploadPrepPanel` s'affiche désormais en overlay
  centré (fond assombri), toujours au même endroit à l'écran quelle que
  soit la ligne cliquée ou le défilement de la Bibliothèque — plus
  besoin de scroller pour le trouver. Ferme au clic sur le fond, `Échap`,
  ou le bouton "Fermer" existant ; si un groupe est déjà mis en scène
  (`.torrent`/`.nfo` écrits) mais pas encore envoyé, une confirmation
  est demandée avant de fermer (rien n'est perdu côté serveur — le
  fichier reste mis en scène, réutilisé sans recopie si le panneau est
  rouvert — mais il faudrait sinon rouvrir pour retrouver le bouton
  d'envoi).

### Corrigé

- **Sécurité — lecture/écriture de fichier arbitraire via les chemins
  d'upload** (audit sécurité 2026-09-09) : `staged_name`/`source_path`
  (`POST /gapscan/prepare-upload/preview` et `/commit`) et `staged_path`
  (`/prepare-upload/send`, `/verify-integrity`) étaient des chaînes
  libres fournies par le client, jamais revalidées côté serveur — un
  `staged_name` absolu ou avec `..` pouvait faire écrire hors du dossier
  de mise en scène (l'opérateur `/` de `pathlib` ignore silencieusement
  le préfixe quand l'opérande droit est absolu), et un `source_path`
  arbitraire pouvait faire lire n'importe quel fichier lisible par le
  processus. Corrigé : `source_path` doit désormais avoir été
  effectivement retourné par un scan GapScan connu
  (`upload_prep._validate_known_source_paths`, contre
  `gapscan_runner.results()`) ; tout chemin dérivé de `staging_dir`
  (`staged_path`, `.nfo`, `.torrent`) est vérifié rester sous ce dossier
  via `upload_prep.validate_staged_path()` (résolution réelle du
  chemin, pas une simple concaténation).

- **Sécurité — itérations PBKDF2 sous la recommandation OWASP actuelle**
  (audit sécurité 2026-09-09) : `260 000` → `600 000` itérations pour le
  hachage des mots de passe de compte (`nfogen/accounts.py`). Rétro-
  compatible — le nombre d'itérations est stocké dans chaque hash, les
  comptes déjà créés continuent de se vérifier normalement.

### Modifié

- **Bannières de section en `.webp` (au lieu de `.png`)**
  ("j'ai vue que les banniere de base sont des
  webp `[img]/images/banners/c411-informations.webp[/img]`" — les
  bannières natives de C411 sont servies en `.webp`). Test pour voir si
  le format fait partie des critères de rendu `[img]` de C411, en plus du
  domaine — `scripts/generate_upload_banners.py` régénère
  `assets/banners/*.webp` (lossless), `upload_prep.py` pointe dessus.
  **Si les bannières restent des liens texte malgré ce changement**, ça
  confirme un whitelist par domaine plutôt que par format — retour prévu
  vers des `[h2]` texte dans ce cas.

### Ajouté

- **Seed d'une release C411 déjà possédée, sans re-upload**
  ("est-ce pas possible de recuperer le
  torrent [...] afin de seed ce meme fichier ?") : pour un titre déjà
  couvert sur C411, si le fichier local correspond EXACTEMENT (taille +
  team + résolution/source/codec/langues) à une release existante,
  bouton "Seed possible" dans la Bibliothèque — télécharge son
  `.torrent` (`GET /api?t=get&id={guid}`, confirmé fonctionnel avec la
  seule clé API), l'ajoute à qBittorrent **en pause** pointé sur le
  fichier local, attend la vérification réelle des pièces par
  qBittorrent avant de reprendre le seed. Aucune correspondance
  ambiguë (zéro ou plusieurs candidats) n'est jamais proposée. Tout
  torrent ajouté par nfogen (celui-ci et l'auto-seed existant après
  upload direct) porte désormais le tag qBittorrent `NFOGEN`.

- **Vérification approfondie du fichier vidéo avant un upload direct**
  (AUTOMATION.md, sous-projet 7, brainstorm 2026-09-08/09 : "il faut que
  le média soit sûr de respecter les règles du profil/tracker [...]
  meme si il ny a rien de marqué faut trouvé a la limite declanché une
  verifi hardcore") : nouveau `nfogen/video_integrity.py` — décode
  réellement le fichier (`ffmpeg -v error -f null -`), compare durée
  réelle/annoncée (troncature) et offsets audio/vidéo (désync), en plus
  des métadonnées déjà fournies par MediaInfo. Tourne en tâche de fond
  (`nfogen/integrity_job_runner.py`, même patron que la mise en scène)
  avant **tout** clic "Uploader directement" — jamais pour "Créer un
  brouillon". Échec ⇒ bloqué complètement (ni brouillon ni upload),
  signalé pour action manuelle — jamais de dégradation silencieuse.
  Nouvelle dépendance système : `ffmpeg` (déjà utilisé comme outil de
  test dans le projet, promu ici en dépendance d'exécution réelle).

- **Packs de saisons "INTÉGRALE"** (suite
  au tag d'équipe ci-dessous : "si toute les saison provienne de la meme
  team alors on peut faire un pack INTEGRALE d'une serie") :
  `detect_season_packs()` (`nfogen/gapscan_library.py`) détecte les runs
  de saisons consécutives d'une même série partageant la même équipe et
  un chemin local résolu, exposés par `GET /gapscan/library`
  (`season_packs`) et affichés dans un nouveau bloc "Packs disponibles"
  de la Bibliothèque. Le bouton "Préparer le pack" fusionne les saisons
  concernées et ouvre l'aperçu d'upload habituel (`UploadPrepPanel`,
  `POST /gapscan/prepare-upload/preview` gagne un champ `season_pack`) —
  mise en scène en un seul groupe multi-saisons, dossiers `Sxx/` par
  saison. Nommage `SxxSyy`/`INTÉGRALE` déclaratif via `rules.json`
  (`video.name_proposal.season_pack`, confirmé par le wiki C411
  "Nommage de l'upload") — jamais en dur en Python, cohérent avec le
  principe agnostique du projet. Limitation connue : une saison absente
  de la page/du filtre Bibliothèque courant désactive le bouton (les
  chemins locaux de cette saison ne sont pas résolvables sans elle).

- **Tag d'équipe dans la Bibliothèque** (repérer d'un coup d'œil quelles saisons d'une même série partagent la
  même équipe, en vue d'un futur pack "INTÉGRALE") : `LibraryItem` gagne
  `team`, extrait du `scene_name` Radarr/Sonarr (`extract_team_tag()`,
  déjà utilisé dans `upload_prep.py`) — nouvelle colonne "Team" dans le
  tableau, `—` si aucun tag détecté.

- **Charte graphique nfogen + enrichissement TMDB de la description
  d'upload** (inspiré de la présentation
  auto-générée de C411 elle-même) :
  - Nouveau client TMDB (`nfogen/tmdb_client.py`) : ajoute Pays,
    Créateur(s) (séries), Note TMDB et lien IMDB — absents des deux API
    Radarr/Sonarr, confirmé par des dumps réels. Cle API TMDB globale,
    optionnelle (config "Réglages" ci-dessous) ; en son absence ou en cas
    d'échec de l'appel, ces champs disparaissent simplement de la
    description (jamais bloquant pour l'envoi).
  - Tableau BBCode détaillé par piste audio/sous-titres (canaux, codec,
    débit, sample rate, drapeau via flagcdn.com), à la place de la
    simple liste de langues — détail extrait de MediaInfo
    (`nfogen/extract.py`), langue→drapeau résolu par le nouveau module
    `nfogen/languages.py`.
  - 4 bannières de section ("Informations"/"Synopsis"/"Détails
    techniques"/"Téléchargement") aux couleurs réelles de l'appli nfogen
    (`#141d19`/`#6bc9b3`) avec crédit "nfogen.nfo", remplaçant les `[h2]`
    texte — assets statiques générés une fois
    (`scripts/generate_upload_banners.py`, dépendance dev-only Pillow) et
    hébergés via `raw.githubusercontent.com` (pas de bannières C411
    réutilisées : elles appartiennent à un autre utilisateur du tracker).

- **Ajout automatique à qBittorrent après un upload direct**
  ("le torrent n'est jamais envoyé à qbit !!!!")
  : `send_to_tracker(direct=True)` ajoute désormais le `.torrent` déjà en
  scène à qBittorrent juste après un envoi réussi — le `.torrent` local
  porte déjà `source=C411` (voir plus haut), plus besoin du dépôt manuel
  dans "À mettre en seed" pour ce mode. Jamais pour un brouillon (reste
  privé tant que non finalisé). Best-effort : qBittorrent non configuré
  ou échec d'ajout → `SendResult.seed_warning`, jamais bloquant (l'upload
  C411 a déjà réussi à ce stade).

- **Conteneur et format HDR dans la description d'upload**
  (en construisant un template C411 personnel
  avec `{{CONTAINER}}`/`{{HDR}}`) : `extract_video_metadata()` gagne
  `container` (dérivé de l'extension du fichier mis en scène — fiable,
  jamais ambigu) et `hdr_format` (best-effort, MediaInfo). Ajoutés à la
  ligne vidéo (`x265 2160p (UHD BluRay) Dolby Vision`) et une nouvelle
  ligne "Conteneur" dans `upload_description.j2`.

- **Upload direct vers C411, distinct du brouillon** (retour d'un membre
  de l'équipe C411, 2026-09-07) : un vrai endpoint d'upload direct existe
  (`POST /api/torrents`, multipart, part réellement en modération) —
  jamais découvert lors de l'exploration initiale du sous-projet 5
  (2026-09-04), qui s'était arrêtée sur `/api/user/drafts`. Nouveau
  `C411UploadClient.upload_torrent()`, `send_to_tracker(direct=True)`,
  et dans "Préparer l'upload" un second bouton **"Uploader directement"**
  à côté de **"Créer un brouillon"** (renommé), avec confirmation avant
  l'envoi (irréversible côté C411, contrairement au brouillon). Forme
  exacte de la réponse pas encore confirmée en conditions réelles.

- **Avertissement si la présentation sera incomplète (clé TMDB manquante)**
  (retour C411, 2026-09-07 : "tous les éléments doivent y figurer... c'est
  obligatoire") : `SendResult`/`SendToTrackerResult` gagnent
  `presentation_warning`, affiché dans "Préparer l'upload" au même endroit
  que l'avertissement anti-doublon — signale que Pays/Créateur(s)/Note
  TMDB/lien IMDB manqueront tant que la clé API TMDB n'est pas configurée
  (voir Réglages). Jamais bloquant, comme le reste des avertissements.

- **Tag `source` dans le `.torrent` généré** (retour d'un membre de
  l'équipe C411, 2026-09-07) : `torrent_builder.build_torrent()` gagne un
  paramètre `source`, câblé depuis `tracker_profile.torrent_source()`
  (nouveau champ `rules.json` → `tracker.torrent_source`, `"C411"` pour
  le profil livré). Ce tag modifie le hash du torrent — mécanisme utilisé
  par la plupart des trackers privés pour reconnaître un torrent comme le
  leur. Piste de simplification pour la mise en seed (sous-projet 6), pas
  encore vérifiée en conditions réelles — le dépôt manuel du `.torrent`
  re-signé reste la voie documentée pour l'instant.

- **Configuration globale migrée vers Réglages** : le panneau "Configuration globale" (Sonarr/Radarr/
  qBittorrent/mise en scène/mappings de chemins, plus la nouvelle clé API
  TMDB) quitte la page Bibliothèque pour la page Réglages — ces réglages
  ne sont pas liés au profil de tracker actif. La page Bibliothèque garde
  uniquement le panneau "Configuration du profil" (clé/URL/adresse
  d'annonce du tracker, namespacées par profil).

- **Vérification SSL qBittorrent désactivable** : la connexion à un WebUI qBittorrent en HTTPS local
  échouait systématiquement (`certificate verify failed: self-signed
  certificate`) — httpx vérifie les certificats TLS par défaut, ce que
  ne satisfait jamais un certificat auto-signé, très courant sur un
  réseau domestique/privé. Nouvelle case à cocher "Vérifier le
  certificat SSL de qBittorrent" (activée par défaut — l'utilisateur
  l'assouplit explicitement pour SON instance, jamais désactivé
  silencieusement).

- **Description BBCode d'upload enrichie**
  : le gabarit par défaut (`upload_description.j2`) affichait beaucoup
  moins d'informations que celles réellement disponibles — `audio_languages`
  était même câblé en dur à `[]`, jamais rempli. Ajout de la date de
  sortie, la durée, la classification, le studio/la chaîne (confirmés
  disponibles sur Radarr/Sonarr en conditions réelles, `releaseDate`/
  `runtime`/`certification`/`studio`/`network`), des vraies langues
  audio/sous-titres et du débit vidéo (extraits du fichier réel via
  MediaInfo, jamais utilisés jusqu'ici), et du nom de release/team/nombre
  de fichiers/taille totale. Pas de "pays de production" — absent des
  deux API, jamais deviné.

- **Généralisation tracker-agnostique** (AUTOMATION.md, sous-projet 4b) :
  les quatre dernières valeurs spécifiques à C411 câblées en Python
  (codes de catégorie Torznab, barème de taille de pièce torrent, codes
  de langue MediaInfo pour le préfixe MULTI, noms des champs
  d'identifiants) déménagent dans une nouvelle section `tracker` du
  profil (`rules.json`), lue par `nfogen/tracker_profile.py`. Les
  identifiants de tracker (`gapscan_config_store.py`) sont désormais
  namespacés par profil (compat ascendante sans script de migration :
  les anciens champs plats continuent de fonctionner pour `c411`).
  `c411_client.py` renommé en `torznab_client.py` (le protocole était
  déjà générique, seul le nom trompait). Côté frontend, un
  `ProfileContext` partagé pilote un **sélecteur de profil unique dans
  l'en-tête** (remplace le "Scan C411" en dur et le sélecteur local de
  "Générer") ; le panneau "Préparer l'upload" garde un override de
  profil propre à chaque média, indépendant du profil actif global.
- **Mise en scène de fichiers + création de `.torrent`**
  (`nfogen/file_staging.py`, `nfogen/torrent_builder.py`) : hardlink avec
  repli copie si périphérique différent (jamais de modification du fichier
  source), création de torrent conforme C411 via `torf` — deuxième brique
  du pipeline d'automatisation upload (voir [AUTOMATION.md](AUTOMATION.md)).
- **Proposition de `release_name` agnostique du tracker** : normalisation de
  la source et des codecs vidéo/audio entièrement pilotée par profil
  (`rules.json` — `source_aliases`/`video_codec_aliases`/
  `audio_codec_aliases`), plus aucun câblage spécifique à C411 dans
  `name_proposal.py` — troisième brique du pipeline.
- **Détection heuristique d'upscale** (`rules.py:upscale_warnings`) :
  avertit quand le débit réel (bits-par-pixel) est anormalement bas pour le
  codec annoncé dans le `release_name`, indice de source ré-encodée en une
  résolution supérieure sans vrai gain de détail. Seuils configurables par
  profil, jamais bloquant.
- **Orchestration nommage → mise en scène + `.torrent`**
  (`nfogen/upload_prep.py`) : à partir de chemins locaux résolus, calcule
  un nom de release par groupe (groupement automatique par tag d'équipe
  détecté — un pack assemblé depuis plusieurs releases devient plusieurs
  uploads distincts), avec un aperçu sans écriture disque avant toute mise
  en scène. Bouton "Préparer l'upload" sur la page GapScan. Quatrième
  brique du pipeline d'automatisation.
- **Génération du `.nfo` intégrée à "Préparer l'upload"** : `commit_upload`
  génère et met en scène un `.nfo` (un seul par groupe, même pour un pack
  multi-fichiers) à côté du média et du `.torrent`, en réutilisant le
  moteur `nfogen.generate()` existant — aucune génération manuelle
  séparée nécessaire.
- **Filtre Type + pagination serveur sur GapScan** : `GET /gapscan/results`
  accepte maintenant `media_type`/`genre` (Animé/Documentaire, dérivé de la
  catégorie C411 du match trouvé) en plus du filtre statut existant, avec
  pagination côté serveur (`page`/`page_size`) — supporte des
  bibliothèques de 1000+ titres sans tout charger d'un coup. Un seul menu
  "Type" côté frontend (Films, Séries, Films d'animation, Séries animées,
  Documentaires films/séries) plutôt que deux menus séparés à combiner.
- **Titre corrigeable dans "Préparer l'upload"** : le titre déduit du nom
  de fichier ne correspond pas toujours au titre officiel attendu par le
  tracker (ex. "A Guy And A Girl" au lieu de "Un Gars, Une Fille") — champ
  éditable + bouton "Recalculer" avant confirmation (`title_override`,
  jusqu'ici indisponible), **pré-rempli avec le titre déjà connu**
  (Sonarr/Radarr) plutôt que de repartir du nom de fichier. Ponctuation
  naturelle retirée entièrement à la normalisation, jamais convertie en
  point ; caractères accentués translittérés (`é` → `e`, pas supprimés) ;
  chaque mot du titre capitalisé (convention scene).

### Corrigé

- **Bibliothèque très lente** ("5 à 10
  secondes" au chargement, "5 à 10 secondes de plus" à chaque frappe de
  recherche) — deux causes réelles cumulées, identifiées par débogage
  systématique (pas devinées) :
  - **Zéro debounce côté frontend** : le champ recherche relançait un
    appel `GET /gapscan/library` complet à **chaque frappe**. Recherche
    désormais debouncée (400ms, `LibraryPage.tsx`).
  - **Zéro cache côté backend, N+1 réel** : `gapscan_library.list_library()`
    recalculait tout depuis Radarr/Sonarr à chaque appel, et
    `SonarrClient.list_season_files()` fait un appel HTTP **par série**
    (`list_episode_files`) — coûteux sur une grosse bibliothèque. Nouveau
    cache en mémoire, courte durée (30s), invalidé immédiatement par un
    scan qui vient de se terminer (`nfogen/api.py:_cached_library_items`).

### Ajouté

- **AV1 reconnu comme codec vidéo** dans le profil c411
  (`video_codec_aliases`) : n'était pas listé, laissant le champ
  `video_codec` vide (et le champ manquant révélait au passage le bug du
  point traînant avant `-TEAM` corrigé ci-dessous).

### Ajouté

- **Avertissement "marqueur de qualité manquant"** (`rules.py:source_marker_warnings`,
  nouvelle clé `source_marker_checks` dans `rules.json`) : un BluRay dont
  le débit vidéo réel passe sous un seuil configuré (profil c411 : 8000
  kb/s) sans le marqueur attendu (`HDLight`) déjà présent dans le nom est
  signalé avant confirmation (un upload C411 avait été refusé
  ("le débit vidéo … est inférieur au seuil … ajoute HDLight")). Jamais
  bloquant, même esprit que l'heuristique anti-upscale existante.

### Ajouté

- **Envoi vers C411 sous forme de brouillon** (AUTOMATION.md, sous-projet
  5) : nouveau bouton "Envoyer à C411" dans "Préparer l'upload", visible
  après confirmation locale (sous-projet 4) — crée (ou met à jour) un
  **brouillon** via `POST`/`PATCH /api/user/drafts`, jamais une
  soumission réelle : un brouillon reste privé, lié au compte, et
  nécessite une finalisation manuelle sur le site C411 (aucun endpoint
  "soumettre" n'existe côté API). Description BBCode générée depuis un
  nouveau gabarit (`upload_description.j2`) alimenté par des métadonnées
  Radarr/Sonarr récupérées **à la demande** (`get_movie_details`/
  `get_series_details`, jamais pendant le scan GapScan). Catégorie/
  sous-catégorie/options C411 calculées depuis le `release_name` déjà
  confirmé (réutilise `rules.captures()`) via un mapping déclaratif par
  profil (`rules.json` → `tracker.upload`). Vérification anti-doublon
  best-effort (`GET /api/torrents/by-tmdb`) avant l'envoi, jamais
  bloquante — dégrade en avertissement pour les séries (pas d'identifiant
  TMDB connu aujourd'hui) ou en cas d'échec réseau.
- **"Confirmer" s'exécute en tâche de fond avec suivi de progression**
  (AUTOMATION.md, sous-projet 4c) : la mise en scène (copie, quand le
  hardlink est impossible entre volumes différents) et la génération du
  `.torrent` (hash complet du contenu) pouvaient bloquer la page sans
  retour pendant plusieurs minutes sur un gros fichier.
  Désormais une tâche de fond suivie en
  pourcentage précis pour chaque étape (copie, `.nfo`, hash torrent),
  plusieurs tâches possibles en parallèle, annulable à tout moment.
  Nouvel encart "Transferts en cours" sur la page GapScan, indépendant du
  panneau d'upload — visible même après un rechargement de page.
- **Bibliothèque locale et scan ciblé** (AUTOMATION.md, sous-projet 8) :
  nouvelle vue "Bibliothèque" (`/library`), séparée de "Scan C411" —
  inventaire Sonarr/Radarr brut via `GET /gapscan/library`, **zéro appel
  tracker**, rechargement quasi instantané même sur une grosse
  bibliothèque. Filtres (recherche texte, type, genre **Radarr/Sonarr**,
  ajouté depuis N jours, déjà traité), sélection multiple, bouton
  "Vérifier sur le tracker (N sélectionnés)" qui lance un scan **restreint**
  à cette sélection (`POST /gapscan/run` gagne un champ `selection`, des
  clés stables `movie_key`/`series_key` réutilisées entre les deux
  fonctionnalités) — évite de rescanner toute la bibliothèque pour
  vérifier un seul titre ajouté récemment. Historique persistant des
  titres déjà confirmés/envoyés (`nfogen/upload_history_store.py`), jamais
  basé sur le contenu du dossier staging. Le scan bulk existant ("Lancer
  un scan") reste inchangé et coexiste avec le scan ciblé.
- **Fusion de "Scan C411" dans "Bibliothèque"** ("ça fait doublon") : une seule page (`/library`)
  désormais — elle affiche le statut du **dernier scan connu** pour
  chaque titre ("Non vérifié" sinon, sans jamais réinterroger le
  tracker juste pour l'afficher), garde tous les filtres des deux
  anciennes pages (recherche, type, genre bibliothèque **et** genre
  tracker — distincts —, statut, ajouté depuis, déjà traité), la
  configuration Sonarr/Radarr/tracker, le scan complet (bulk) et le scan
  ciblé (sélection) — qui reste désormais sur place au lieu de rediriger
  vers une autre page.
- **Intégration qBittorrent — mise en seed après upload** (AUTOMATION.md,
  sous-projet 6) : nouvelle file d'attente "À mettre en seed"
  (`/seed-queue`) pour les titres déjà envoyés à C411 en attente du
  `.torrent` re-signé (récupération confirmée impossible à automatiser —
  l'endpoint C411 exige une session navigateur, pas la clé API — import
  manuel donc). nfogen l'ajoute alors à qBittorrent, pointé sur le
  contenu déjà mis en scène (jamais un nouveau transfert), même
  longtemps après le Confirmer d'origine. La même page gagne une section
  **"En cours de seed"** (lecture seule, `GET /gapscan/seed-status`) :
  nom, taille, progression, ratio, état et vitesse d'envoi de chaque
  torrent actif sur qBittorrent ("je
  voudrais s'avoir ce que je seed actuellement via mon qbit").
- **Journal en direct d'un scan** : sous la barre de progression,
  affichage des derniers titres traités (titre, statut) — ne se vide
  plus tout seul à la fin du scan (reste consultable après coup), seul
  un nouveau scan ou le bouton "Vider les logs" le réinitialise.

### Corrigé

- **"Débit vidéo" absent du `.nfo`, upload C411 rejeté** : `pymediainfo`
  faisait une analyse partielle (`parse_speed=0.5`, valeur par défaut) qui
  n'isole pas toujours la taille du flux vidéo seul sur un encodage CRF
  (HandBrake) à plusieurs pistes audio — le champ "Bit rate" de la section
  Video manquait alors totalement, faisant échouer la description
  "Générée automatiquement" de C411 côté modération. Analyse complète
  forcée (`parse_speed=1.0`) pour la génération de `.nfo` et l'extraction
  structurée (`video_bit_rate`, consommée par l'heuristique anti-upscale —
  qui pouvait rester silencieusement inactive pour la même raison).
- **Point trainant avant le tiret du tag d'équipe** quand un champ du
  gabarit de nom est vide (ex. codec vidéo non détecté dans le nom de
  fichier) : `...DTS.5.1.-LAZARUS` au lieu de `...DTS.5.1-LAZARUS`. C411
  attend le tag d'équipe collé directement au dernier champ, jamais
  précédé d'un point (`name_proposal.py`).
- **Titre/aperçu périmés en ouvrant "Préparer l'upload" sur une ligne
  différente sans fermer la précédente** : React réutilisait la même
  instance du panneau, gardant le titre corrigé et l'aperçu de la ligne
  d'avant au lieu de repartir de la nouvelle.
- **"Calcul de l'aperçu" jusqu'à ~10 minutes** : régression introduite par
  le correctif "Débit vidéo" ci-dessus — forcer `parse_speed=1.0`
  systématiquement faisait relire l'intégralité de chaque fichier à
  chaque extraction MediaInfo (coûteux sur un NAS pour un gros fichier),
  même quand l'analyse rapide (`0.5`, défaut) donnait déjà un débit vidéo
  exploitable. Corrigé : analyse rapide d'abord, analyse complète
  seulement si le débit vidéo manque réellement.
- **GapScan classait à tort des titres en "Qualité supérieure
  disponible"** quand une release C411 strictement équivalente existait
  déjà (`quality.py:SOURCE_RANK`) : une version locale scene taguée
  `WEB-DL` était comparée à une release C411 taguée `WEB` comme si
  c'étaient deux sources différentes — alors que C411 normalise
  WEBDL/WEB-DL/WEBRip vers `WEB` à l'upload (voir `source_aliases`).
  Van Wilder 3 (2009), déjà uploadé par l'utilisateur
  lui-même, signalé comme gap.
- **Nom proposé sans tag de langue malgré des pistes FR/EN réelles dans le
  fichier** (`upload_prep.py`) : `preview_upload` déduit maintenant un
  indice de langue depuis les vraies pistes audio détectées par MediaInfo
  quand le nom de fichier n'en porte aucun (plusieurs langues → indice
  combiné pour déclencher le préfixe `MULTI` attendu par C411).
- **Un scan "Films seulement"/"Séries seulement" effaçait l'autre type**
  déjà scanné précédemment (`run_gapscan`) — `only` ne devait restreindre
  que ce qui est réinterrogé côté C411, jamais ce qui est conservé du
  dernier scan.
- **`scripts/install.sh` n'installait jamais l'extra `automation`** (le
  paquet `torf`, nécessaire pour générer le `.torrent`) — toute
  installation faite via ce script (ou `update.sh`, qui l'appelle)
  affichait "Génération de .torrent indisponible : pip install
  nfogen[automation]" dès qu'on cliquait sur "Confirmer" dans "Préparer
  l'upload", sans que rien ne le signale avant ce moment précis.
- **Aucun dossier de mise en scène écrivable par défaut** : sans
  configuration manuelle de `staging_dir`, rien n'empêchait de pointer par
  erreur vers le NAS source (accédé en LECTURE SEULE, voir AUTOMATION.md
  sous-projet 1) — `[Errno 30] Read-only file system` au moment de
  "Confirmer". `scripts/install.sh` crée
  désormais `/var/lib/nfogen/staging` (même traitement que les profils :
  jamais touché par une mise à jour) et le pré-remplit dans
  `gapscan_config.json` UNIQUEMENT si aucun `staging_dir` n'est déjà
  choisi.
- **"Confirmer" plantait avec `[Errno 17] File exists`** quand un fichier
  restait dans le dossier de mise en scène après un essai précédent. `commit_upload()` s'appuie désormais
  sur l'historique "déjà traité" (sous-projet 8) pour décider : un titre
  jamais confirmé/envoyé avec succès est régénéré sans risque (toujours
  depuis la source locale déjà sur le NAS, **jamais un nouveau
  téléchargement**) ; un titre déjà confirmé/envoyé — potentiellement en
  cours de seed — fait lever un message d'erreur clair au lieu d'un
  écrasement silencieux (l'intégration qBittorrent/Transmission, sous-projet
  6, n'existe pas encore pour vérifier réellement l'état de seed).
- **Un fichier déjà mis en scène se faisait intégralement re-copier**
  depuis le NAS à chaque nouvelle tentative de "Confirmer" — régression
  du correctif ci-dessus : sur un montage réseau où le hardlink est
  impossible (repli copie complète), régénérer un dossier de mise en
  scène déjà présent rejouait la copie en entier, ressenti par
  l'utilisateur comme un re-téléchargement ("il me re télécharge les
  mkv"). `stage_file`/`stage_files`
  reconnaissent désormais un fichier déjà en place et de la même taille
  que sa source : ni hardlink ni copie refaits dans ce cas, régénération
  réservée au vrai déchet (taille différente).
- **"Confirmer" plantait encore avec un `File exists` brut** quand le
  `.torrent` d'un essai précédent restait dans le dossier de mise en
  scène — le correctif précédent ne
  protégeait que le fichier média mis en scène : `torf` (génération du
  `.torrent`) refuse nativement d'écraser un fichier existant
  (`torf.WriteError`), jamais intercepté jusqu'ici. `build_torrent()`
  gagne le même `overwrite` que `stage_file`, traduit désormais en
  message clair — un titre déjà confirmé/envoyé voit aussi son `.torrent`
  et son `.nfo` protégés (jamais retouchés), comme le fichier média.
- **"Envoyer à C411" n'attachait jamais `.torrent`/`.nfo` au brouillon**
  (quatre essais réels successifs,
  chacun vérifié en conditions réelles) : le corps JSON de `POST`/`PATCH
  /api/user/drafts` envoyait `.torrent`/`.nfo` sous les clés `torrent`/
  `nfo` (titre/description corrects, fichiers ignorés) ; un essai en
  `multipart/form-data` a tout cassé (titre compris — cet endpoint
  n'accepte pas le multipart, annulé) ; renommer les clés en
  `torrentFile`/`nfoFile` (déduites d'un brouillon vide relu via l'API)
  ne suffisait toujours pas, ni en simple chaîne base64, ni en objet
  `{"name": ..., "data": ...}` (déduit d'un brouillon web réel relu).
  **Format réel confirmé** : des champs **plats**
  `torrentFileName`/`torrentFileData` et `nfoFileName`/`nfoFileData` —
  l'API restructure ces champs plats en objets imbriqués à la lecture
  (asymétrie écriture/lecture jamais documentée). `create_draft()`/
  `update_draft()` gagnent `torrent_filename`/`nfo_filename`.
- **Brouillon toujours nommé "Brouillon sans titre" sur le site C411** — le champ `name` (libellé affiché
  dans la liste des brouillons, distinct du `title`) n'était jamais
  envoyé, rendant les brouillons impossibles à distinguer entre eux.
  Aligné sur le titre de la release.
- **Vérification anti-doublon C411 jamais effectuée pour les séries** :
  l'avertissement "identifiant TMDB inconnu pour ce média" s'affichait
  systématiquement pour toute série.
  Supposé à tort être une limitation permanente de Sonarr (identification
  par TVDB) — **infirmé en conditions réelles** : Sonarr expose bien un
  `tmdbId` par cross-reference (confirmé sur une vraie instance,
  `"tmdbId": 63174` pour Lucifer, à côté de son `tvdbId`), simplement
  jamais lu par nfogen jusqu'ici. `sonarr_client.py`/`gapscan.py`/
  `gapscan_library.py` le récupèrent désormais — la vérification
  anti-doublon fonctionne pour une série comme pour un film.

### Modifié

- **Mise en page plus large** : le conteneur principal (toutes les pages)
  passe de 1024px à 1280px de large — évite les badges/actions qui
  retombaient à la ligne sur le tableau GapScan.

## [2.0.0] - 2026-08-27

Première version réellement suivie : capture l'état complet du projet à
ce jour, pas un delta depuis `0.1.0` (jamais tenu à jour). Bump majeur
pour marquer ce point de départ, pas une rupture de compatibilité isolée.

### Ajouté

- **Génération de NFO pilotée par profils** (`rules.json` + templates
  Jinja2) : vidéo (MediaInfo), audio, jeux, ebook, impression 3D. Profil
  C411 fourni par défaut, remplaçable/surchargeable.
- **Proposition automatique de `release_name`** à partir des noms de
  fichiers seuls (packs, tags de langue/équipe, résolution/codec/source).
- **Extraction vidéo côté navigateur** (WebAssembly, MediaInfo.js) : pas
  d'upload nécessaire pour générer un NFO vidéo.
- **API HTTP** (FastAPI) + **frontend** (React/Vite/Tailwind) : génération,
  gestion de profils (CRUD + export/import `.zip`), réglages.
- **Authentification** : token API partagé et/ou comptes nommés
  (PBKDF2-HMAC-SHA256, sessions cookie httpOnly, anti-bruteforce).
- **GapScan** : compare la bibliothèque Sonarr/Radarr au catalogue C411
  (API Torznab) pour repérer les candidats à l'upload — détection de gap
  par qualité/langue, repli par titre (y compris titres alternatifs FR),
  persistance des résultats sur disque, scan incrémental avec expiration,
  scan par catégorie (films/séries), export CSV.
- **Résolution de chemins NAS** (`nfogen/path_mapping.py`) : mapping de
  chemins distant/local par connexion Sonarr/Radarr, validation à chaque
  scan — première brique du pipeline d'automatisation upload (voir
  [AUTOMATION.md](AUTOMATION.md)).
- **Déploiement** : script natif Debian/Ubuntu (`scripts/install.sh`,
  idempotent, TLS optionnel via Caddy) et image Docker.
- **Sécurité** : plusieurs audits successifs (ReDoS, timing attacks,
  TOCTOU, fuite de clé API, CSRF, en-têtes HTTP) — historique complet
  dans [ROADMAP.md](ROADMAP.md).

## [0.1.0] - 2026-06-28

Tag initial, jamais suivi de mises à jour de version ni de changelog.
