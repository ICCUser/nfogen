# Security Policy

## Supported versions

Seule la derniere version de `main` recoit des correctifs de securite.
Versionnage SemVer depuis `2.0.0` (2026-08-27, voir `CHANGELOG.md`) : pas
de maintenance retroactive sur une version anterieure taggee, un correctif
de securite arrive toujours sur `main` d'abord.

| Version          | Supported          |
| ---------------- | ------------------ |
| `main` (HEAD)    | :white_check_mark: |
| Versions taggees anterieures | :x: |

## Reporting a Vulnerability

Ne pas ouvrir d'issue publique. Signaler en prive :

- **GitHub** : "Report a vulnerability" de l'onglet Security du depot
  (https://github.com/ICCUser/nfogen/security/advisories/new).
- A defaut : issue vide demandant un canal prive, ou contact via le profil
  GitHub du mainteneur.

### A inclure

- Impact (attaquant non authentifie ? privilege admin requis ?).
- Etapes de reproduction (commande, payload, versions, variables d'env pertinentes).
- Mode de deploiement vise (instance ouverte / token / comptes nommes / frontend servi par l'API).

### Delais

- Accuse de reception : 7 jours.
- Avancement : au moins tous les 14 jours.
- Decision (accepte/infos complementaires/decline) : sous 30 jours.

## Posture de securite

nfogen est concu pour plusieurs administrateurs d'un meme tracker (un seul
role "admin"). Composants sensibles :

- **Authentification** : connexion web par compte nomme
  (`NFOGEN_ACCOUNTS_FILE`) avec TOTP obligatoire (codes de secours a usage
  unique, stockes hashes), sessions en cookie `httpOnly` (jamais en
  `localStorage`), mots de passe en PBKDF2-HMAC-SHA256 comparees en temps
  constant. Throttle anti-bruteforce par compte : 5 echecs -> 30 s, compte
  commun aux etapes mot de passe et TOTP. Le token API partage
  (`NFOGEN_API_TOKEN`) est reserve aux appels automatiques : il ne permet
  ni la connexion web ni la gestion des comptes (`/accounts*` = sessions
  seulement). Perte du telephone et des codes : `nfogen accounts
  reset-totp <identifiant>` sur le serveur, sous l'utilisateur du service
  et avec son environnement (`sudo -u nfogen sh -c 'set -a; .
  /etc/nfogen/nfogen.env; set +a; /opt/nfogen/.venv/bin/nfogen accounts
  reset-totp <identifiant>'`), jamais en root (le fichier des comptes
  deviendrait illisible pour le service) ; les sessions deja ouvertes
  ne sont pas revoquees par la CLI (redemarrer nfogen). Budget de force
  brute TOTP : le compteur n'est pas remis a zero par un mot de passe
  correct, donc une fois verrouille, un essai toutes les 30 s environ
  (3 codes valides sur 10^6 par essai, soit moins de 1 % par jour), ce
  qui exige le mot de passe et se voit tres nettement (429 constants) ;
  un verrou exponentiel est prevu. Passkeys non
  disponibles en HTTP sur IP (prevues avec HTTPS et un nom).
- **Cles API nommees** : creees et revoquees en session web avec un code
  TOTP frais, stockees uniquement en SHA-256 (la cle n'est montree qu'une
  fois), fichier en `0600` ecrit de facon atomique, revocation immediate
  (fichier relu a chaque appel). Une cle est refusee sur la connexion,
  `/accounts*`, `/account/*` et `/api-keys*` ; supprimer un compte revoque
  les cles qu'il a creees. `NFOGEN_API_TOKEN` reste accepte mais est
  deconseille au profit de ces cles.
- **Generation ouverte par defaut** : `/generate`, `/generate/json` et
  `/propose-name` ne sont proteges que si `NFOGEN_REQUIRE_AUTH_FOR_GENERATE=1`
  est defini. Activez-le sur une instance exposee publiquement.
- **Profils administrateur** : un `rules.json` est fourni par un admin de
  confiance ; les motifs regex qu'il contient sont executes via RE2 (moteur a
  automate, temps lineaire garanti, aucun backtracking exponentiel possible
  par construction), aussi bien a l'ecriture/import du profil qu'a chaque
  generation (protection ReDoS, cf. `nfogen/rules.py`).
- **Templates** : rendus dans un `SandboxedEnvironment` Jinja2 (dependance
  `jinja2>=3.1.6`, qui corrige des contournements de sandbox publics).

L'historique des correctifs de securite figure dans `ROADMAP.md` (section
"Audit securite") et dans le `git log`.
