"""Chronometrage des stockages persistants de nfogen (resultats GapScan,
inventaire Bibliotheque, historique d'envois) via leur API PUBLIQUE.

Le meme script mesure la version JSON (avant) et la version SQLite (apres) :
il pose a la fois NFOGEN_DATA_DIR (futur) et les quatre variables
NFOGEN_*_FILE historiques vers un dossier temporaire, AVANT d'importer
nfogen. Ce n'est pas un test pytest.

Usage : python scripts/bench_storage.py [--results N] [--inventory N] [--history N]
"""
from __future__ import annotations

import argparse
import os
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

REPETITIONS = 5


def _poser_env(tmp: Path) -> None:
    os.environ.pop("NFOGEN_API_TOKEN", None)  # instance ouverte
    os.environ["NFOGEN_DATA_DIR"] = str(tmp)
    os.environ["NFOGEN_GAPSCAN_CONFIG_FILE"] = str(tmp / "gapscan_config.json")
    os.environ["NFOGEN_GAPSCAN_RESULTS_FILE"] = str(tmp / "gapscan_results.json")
    os.environ["NFOGEN_LIBRARY_INVENTORY_FILE"] = str(tmp / "library_inventory.json")
    os.environ["NFOGEN_UPLOAD_HISTORY_FILE"] = str(tmp / "upload_history.json")


def _mediane_ms(fn, repetitions: int = REPETITIONS, prepare=None) -> float:
    durees = []
    for _ in range(repetitions):
        if prepare is not None:
            prepare()
        t0 = time.perf_counter()
        fn()
        durees.append((time.perf_counter() - t0) * 1000)
    return statistics.median(durees)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--results", type=int, default=5000)
    parser.add_argument("--inventory", type=int, default=5000)
    parser.add_argument("--history", type=int, default=2000)
    args = parser.parse_args()

    with tempfile.TemporaryDirectory(prefix="nfogen-bench-") as tmpname:
        tmp = Path(tmpname)
        _poser_env(tmp)

        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from nfogen import (
            gapscan_results_store,
            library_inventory_store,
            upload_history_store,
        )
        from nfogen.gapscan import GapResult, GapStatus
        from nfogen.gapscan_library import LibraryItem
        from nfogen.quality import ReleaseQuality
        from nfogen.torznab_client import TorznabRelease

        quality = ReleaseQuality(
            raw="Film.2020.MULTi.1080p.BluRay.x264-TEAM", resolution=1080,
            source="BLURAY", codec="x264", languages=["MULTI"], multi=True,
        )
        statuts = list(GapStatus)

        results = [
            GapResult(
                media_type="movie", title=f"Film {i}", year=1980 + i % 45,
                season_number=None, imdb_id=f"tt{i:07d}", tmdb_id=str(i),
                tvdb_id=None, status=statuts[i % len(statuts)],
                local_quality=quality,
                c411_matches=[
                    TorznabRelease(
                        title=f"Film.{i}.2020.MULTi.1080p.BluRay.x264-TEAM",
                        guid=f"guid-{i}", link=f"https://x/{i}", size=8_000_000_000,
                        seeders=3, infohash=f"{i:040x}",
                    )
                ],
                checked_at=time.time(), local_paths=[f"/media/films/Film {i}/film.mkv"],
                path_resolved=True, radarr_movie_id=i,
            )
            for i in range(args.results)
        ]
        items = [
            LibraryItem(
                media_type="movie", title=f"Film {i}", year=1980 + i % 45,
                season_number=None, imdb_id=f"tt{i:07d}", tvdb_id=None,
                tmdb_id=str(i), genres=["Action", "Drame"],
                added_at=time.time() - i * 3600, local_quality=quality,
                radarr_movie_id=i, sonarr_series_id=None,
                already_processed=False, last_processed_at=None,
                key=upload_history_store.key_str(("movie", i)),
                local_paths=[f"/media/films/Film {i}/film.mkv"],
            )
            for i in range(args.inventory)
        ]
        cles = [("movie", i) for i in range(args.history)]

        mesures: list[tuple[str, float]] = []

        mesures.append((f"gapscan_results.save ({args.results})",
                        _mediane_ms(lambda: gapscan_results_store.save(results))))
        mesures.append(("gapscan_results.load",
                        _mediane_ms(gapscan_results_store.load)))
        mesures.append((f"library_inventory.save ({args.inventory})",
                        _mediane_ms(lambda: library_inventory_store.save(items, time.time()))))
        mesures.append(("library_inventory.load",
                        _mediane_ms(library_inventory_store.load)))

        def vider_historique() -> None:
            # Repart d'un historique vide a chaque repetition (JSON : fichier ;
            # SQLite : fichier de base ou son equivalent selon l'implementation).
            for nom in ("upload_history.json",):
                p = tmp / nom
                if p.exists():
                    p.unlink()

        def enregistrer_tout() -> None:
            for k in cles:
                upload_history_store.record(k, kind="sent", release_name=f"Film.{k[1]}-TEAM")

        mesures.append((f"upload_history.record x{args.history}",
                        _mediane_ms(enregistrer_tout, prepare=vider_historique)))
        # L'historique contient maintenant args.history cles (derniere repetition).
        mesures.append((f"upload_history.is_processed x{args.history}",
                        _mediane_ms(lambda: [upload_history_store.is_processed(k) for k in cles])))

        # GET /gapscan/library : inventaire deja precharge dans le store, donc
        # aucun appel Radarr/Sonarr. Statut tracker lu en memoire (runner vide).
        try:
            from fastapi.testclient import TestClient
            from nfogen import api

            client = TestClient(api.app)
            rep = client.get("/gapscan/library", params={"page_size": 50})
            if rep.status_code != 200:
                print(f"AVERTISSEMENT: GET /gapscan/library -> {rep.status_code} {rep.text[:200]}",
                      file=sys.stderr)
            else:
                mesures.append(("GET /gapscan/library (page 50)",
                                _mediane_ms(lambda: client.get("/gapscan/library", params={"page_size": 50}))))
        except Exception as exc:  # noqa: BLE001 -- mesure annexe, jamais bloquante
            print(f"AVERTISSEMENT: mesure de l'endpoint impossible : {exc!r}", file=sys.stderr)

        print(f"Machine : {platform.platform()} | Python {platform.python_version()}")
        print(f"Medianes sur {REPETITIONS} repetitions (ms)")
        largeur = max(len(n) for n, _ in mesures)
        for nom, ms in mesures:
            print(f"{nom.ljust(largeur)}  {ms:12.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
