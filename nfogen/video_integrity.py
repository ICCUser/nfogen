"""Verification physique du fichier video avant un upload DIRECT C411
(jamais un brouillon) -- AUTOMATION.md, sous-projet 7 (repris
2026-09-09). Complementaire (pas un doublon) des verifications de
conformite tracker deja existantes (name_proposal.py, groupe
GroupProposal.blocked) : ici on verifie que le fichier lui-meme est
reellement lisible de bout en bout, pas les regles de nommage/categorie.

Necessite ffmpeg + ffprobe sur le PATH (voir has_ffmpeg()) -- deja
utilise comme outil de TEST dans tests/test_c411.py (HAS_FFMPEG), promu
ici en dependance d'execution reelle (voir Dockerfile/README).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .cancellation import OperationCancelled
from .extract import VIDEO_EXTS

DURATION_TOLERANCE_SECONDS = 5.0
AV_SYNC_TOLERANCE_SECONDS = 0.5
# Troncature mesuree en IMAGES (voir _expected_video_frames) : tolerance
# d'une seconde d'images, ou 0,2 % du total si c'est plus (arrondis de
# duree du conteneur, derniere GOP incomplete).
FRAME_TOLERANCE_SECONDS = 1.0
FRAME_TOLERANCE_RATIO = 0.002
# Messages ffmpeg lies aux horodatages (defauts de multiplexage) : le
# fichier se lit, ils deviennent des avertissements, jamais un refus.
# Tout autre message de niveau "error" reste une erreur.
_TIMESTAMP_NOISE = re.compile(
    r"monoton|timestamp|\bdts\b|\bpts\b|backward in time|invalid duration",
    re.IGNORECASE,
)
# Au-dela, les lignes identiques ou trop nombreuses sont resumees.
_MAX_REPORTED_LINES = 10
# Nombre de fichiers decodes en parallele pour un pack multi-fichiers
# (audit performance, 2026-09-09) -- ffmpeg est CPU-bound, un decodage par
# thread Python tourne dans un vrai sous-processus (le GIL n'est jamais un
# frein ici) ; plafonne volontairement bas pour ne pas saturer un petit
# serveur/NAS meme sur un pack a 24 episodes.
_MAX_CONCURRENT_DECODES = 4


@dataclass
class VideoIntegrityReport:
    passed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def has_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _probe_streams(path: str) -> dict:
    """Renvoie le JSON ffprobe (durees/offsets par piste + duree globale
    du conteneur). Leve RuntimeError si ffprobe echoue ou renvoie du
    JSON invalide -- jamais silencieux, appele uniquement apres
    has_ffmpeg() par integrity_job_runner.py."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries",
         "format=duration:stream=codec_type,start_time,duration,nb_frames,avg_frame_rate"
         ":stream_tags=DURATION,NUMBER_OF_FRAMES",
         "-of", "json", path],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"ffprobe a échoué (code {proc.returncode}).")
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"sortie ffprobe illisible : {exc}") from exc


def _parse_rate(value: object) -> float:
    """"24000/1001" -> 23.976 ; 0.0 si absent ou illisible ("0/0")."""
    try:
        num, _, den = str(value or "").partition("/")
        rate = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 0.0
    return rate if rate > 0 else 0.0


def _parse_clock(value: object) -> float:
    """"01:52:03.041000000" (tag DURATION de Matroska) -> secondes ; 0.0
    si absent ou illisible."""
    try:
        hours, minutes, seconds = str(value or "").split(":")
        return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except ValueError:
        return 0.0


def _tag(stream: dict, name: str) -> object:
    """Tag de piste, quelle que soit sa variante de langue
    ("NUMBER_OF_FRAMES" ou "NUMBER_OF_FRAMES-eng")."""
    for key, value in (stream.get("tags") or {}).items():
        if key.upper().split("-")[0] == name:
            return value
    return None


def _expected_video_frames(video_stream: Optional[dict], total_duration: float) -> tuple[int, float]:
    """`(images attendues, cadence)` d'apres ce que le conteneur annonce, ou
    `(0, cadence)` s'il ne permet pas de le dire. Compte exact quand il est
    ecrit (`nb_frames`, tag NUMBER_OF_FRAMES de mkvmerge), sinon duree de la
    piste video x cadence moyenne. Mesurer en images plutot qu'en temps de
    sortie evite qu'une piste audio un peu plus courte que la video fasse
    croire a une troncature."""
    if video_stream is None:
        return 0, 0.0
    rate = _parse_rate(video_stream.get("avg_frame_rate"))
    for raw in (video_stream.get("nb_frames"), _tag(video_stream, "NUMBER_OF_FRAMES")):
        try:
            count = int(raw)
        except (TypeError, ValueError):
            continue
        if count > 0:
            return count, rate
    if rate <= 0:
        return 0, rate
    duration = 0.0
    try:
        duration = float(video_stream.get("duration") or 0.0)
    except (TypeError, ValueError):
        pass
    duration = duration or _parse_clock(_tag(video_stream, "DURATION")) or total_duration
    return (round(duration * rate), rate) if duration > 0 else (0, rate)


def _summarize(lines: list[str], prefix: str) -> list[str]:
    """Lignes dedoublonnees (ordre conserve, nombre d'occurrences en
    suffixe), plafonnees a `_MAX_REPORTED_LINES` -- un fichier abime peut
    faire ecrire des milliers de fois le meme message a ffmpeg."""
    counts: dict[str, int] = {}
    for line in lines:
        counts[line] = counts.get(line, 0) + 1
    out = [
        f"{prefix}{line}" + (f" (x{n})" if n > 1 else "")
        for line, n in list(counts.items())[:_MAX_REPORTED_LINES]
    ]
    hidden = len(counts) - _MAX_REPORTED_LINES
    if hidden > 0:
        out.append(f"{prefix}… et {hidden} autre(s) message(s) différent(s).")
    return out


def verify_video_file(
    path: str,
    *,
    on_progress: Optional[Callable[[float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> VideoIntegrityReport:
    """Verifie UN fichier video : decode complet (corruption), images
    decodees vs images annoncees (troncature), desync audio/video au
    demarrage. Chaque message ffmpeg est classe : defaut d'horodatage ->
    avertissement, tout autre -> erreur (ffmpeg peut finir avec le code 0
    tout en signalant un fichier abime, ex. "File ended prematurely").
    `on_progress(percent)` (0-99 pendant le decodage, jamais 100 --
    reserve a l'appelant une fois le rapport final construit) est
    appele au fil du decodage via -progress pipe:1. `cancel_event` :
    si fourni et positionne, termine le sous-processus ffmpeg et leve
    OperationCancelled (meme mecanisme que commit_job_runner.py)."""
    try:
        probe = _probe_streams(path)
    except RuntimeError as exc:
        return VideoIntegrityReport(passed=False, errors=[f"Fichier illisible par ffprobe : {exc}"])

    total_duration = float(probe.get("format", {}).get("duration", 0.0) or 0.0)
    streams = probe.get("streams", [])
    video_stream = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio_stream = next((s for s in streams if s.get("codec_type") == "audio"), None)
    expected_frames, frame_rate = _expected_video_frames(video_stream, total_duration)

    errors: list[str] = []
    warnings: list[str] = []
    # `-map 0` mappe AUSSI les pistes de sous-titres --
    # certains codecs de sous-titres (ex. tx3g) n'ont pas d'encodeur par
    # defaut pour le format `null`, ffmpeg echoue immediatement
    # ("Automatic encoder selection failed [...] Default encoder for
    # format null (codec none) is probably disabled") sans decoder une
    # seule frame. On ne s'interesse qu'a l'integrite video/audio ici,
    # jamais aux sous-titres -- `?` rend chaque type de piste optionnel
    # (jamais d'echec si l'un des deux est absent, ex. un fichier audio
    # seul). Pas de `-xerror` : le decodage va jusqu'au bout pour compter
    # les images et rapporter TOUS les problemes, pas seulement le premier.
    # `-fps_mode passthrough` : ni image dupliquee ni supprimee, le
    # compteur `frame=` reflete ce que le fichier contient vraiment.
    proc = subprocess.Popen(
        ["ffmpeg", "-v", "error", "-i", path, "-map", "0:v?", "-map", "0:a?",
         "-fps_mode", "passthrough", "-f", "null", "-progress", "pipe:1", "-nostats", "-"],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )

    last_out_time_seconds = 0.0
    decoded_frames = 0
    for line in proc.stdout:
        if cancel_event is not None and cancel_event.is_set():
            proc.terminate()
            proc.wait()
            raise OperationCancelled("Vérification annulée.")
        line = line.strip()
        if line.startswith("frame="):
            try:
                decoded_frames = int(line.split("=", 1)[1])
            except ValueError:
                pass
        elif line.startswith("out_time_ms="):
            try:
                last_out_time_seconds = int(line.split("=", 1)[1]) / 1_000_000
            except ValueError:
                continue
            if on_progress is not None and total_duration > 0:
                on_progress(min(99.0, 100.0 * last_out_time_seconds / total_duration))

    stderr_output = proc.stderr.read()
    returncode = proc.wait()

    stderr_lines = [line.strip() for line in stderr_output.splitlines() if line.strip()]
    noise = [line for line in stderr_lines if _TIMESTAMP_NOISE.search(line)]
    faults = [line for line in stderr_lines if not _TIMESTAMP_NOISE.search(line)]
    errors.extend(_summarize(faults, "Erreur de décodage : "))
    warnings.extend(_summarize(noise, "Horodatage : "))
    if returncode != 0 and not faults:
        errors.append(f"Décodage interrompu (code {returncode}).")

    if expected_frames > 0 and decoded_frames > 0:
        tolerance = max(frame_rate * FRAME_TOLERANCE_SECONDS, expected_frames * FRAME_TOLERANCE_RATIO)
        if expected_frames - decoded_frames > tolerance:
            errors.append(
                f"{decoded_frames} images décodées sur {expected_frames} annoncées "
                f"({100 * decoded_frames / expected_frames:.0f} %) — fichier probablement tronqué."
            )
    elif total_duration > 0 and (total_duration - last_out_time_seconds) > DURATION_TOLERANCE_SECONDS:
        # Repli sans compte d'images exploitable (cadence inconnue, fichier
        # audio seul) : comparaison en temps, comme avant.
        errors.append(
            f"Durée réelle ({last_out_time_seconds:.1f}s) très inférieure à la durée "
            f"annoncée ({total_duration:.1f}s) — fichier probablement tronqué."
        )

    if video_stream is not None and audio_stream is not None:
        video_start = float(video_stream.get("start_time", 0.0) or 0.0)
        audio_start = float(audio_stream.get("start_time", 0.0) or 0.0)
        gap = abs(video_start - audio_start)
        if gap > AV_SYNC_TOLERANCE_SECONDS:
            errors.append(f"Décalage audio/vidéo détecté ({gap:.2f}s) au démarrage.")

    return VideoIntegrityReport(passed=len(errors) == 0, errors=errors, warnings=warnings)


def verify_staged_media(
    staged_path: str,
    *,
    on_progress: Optional[Callable[[float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> VideoIntegrityReport:
    """`staged_path` : UN fichier (film) ou UN dossier (serie / pack de
    saisons, voir upload_prep.CommitResult.staged_path). Enumere tous
    les fichiers video (extract.VIDEO_EXTS) recursivement et agrege un
    rapport par fichier en un seul VideoIntegrityReport -- erreurs/
    warnings prefixes du nom de fichier pour rester lisibles sur un pack
    multi-fichiers. Decode JUSQU'A `_MAX_CONCURRENT_DECODES` fichiers en
    parallele (audit performance, 2026-09-09 -- un pack de saisons
    entier decode sequentiellement pouvait prendre des dizaines de
    minutes ; ffmpeg tourne dans un vrai sous-processus par fichier,
    aucun frein du GIL Python)."""
    root = Path(staged_path)
    if root.is_file():
        files = [root]
    else:
        files = sorted(p for p in root.rglob("*") if p.suffix.lower() in VIDEO_EXTS)

    if not files:
        return VideoIntegrityReport(passed=False, errors=[f"Aucun fichier vidéo trouvé dans {staged_path}."])

    if len(files) == 1:
        reports = [(0, verify_video_file(str(files[0]), on_progress=on_progress, cancel_event=cancel_event))]
    else:
        reports = _verify_files_concurrently(files, on_progress=on_progress, cancel_event=cancel_event)

    all_errors: list[str] = []
    all_warnings: list[str] = []
    for index, report in sorted(reports, key=lambda item: item[0]):
        file = files[index]
        all_errors.extend(f"[{file.name}] {e}" for e in report.errors)
        all_warnings.extend(f"[{file.name}] {w}" for w in report.warnings)

    return VideoIntegrityReport(passed=len(all_errors) == 0, errors=all_errors, warnings=all_warnings)


def _verify_files_concurrently(
    files: list[Path],
    *,
    on_progress: Optional[Callable[[float], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> list[tuple[int, VideoIntegrityReport]]:
    """Lance `verify_video_file` sur chaque fichier dans un pool borne a
    `_MAX_CONCURRENT_DECODES` threads. `on_progress` recoit la MOYENNE de
    l'avancement de chaque fichier (0 tant qu'il n'a pas commence) --
    n'a de sens que pour une execution concurrente, contrairement a
    l'ancienne formule sequentielle (fichiers precedents a 100%, suivants
    a 0%). Si `cancel_event` est positionne, chaque worker leve
    OperationCancelled individuellement (voir verify_video_file) ; le
    premier recu est propage une fois TOUS les workers termines (jamais
    de sous-processus ffmpeg abandonne en arriere-plan)."""
    progress_lock = threading.Lock()
    per_file_percent = [0.0] * len(files)

    def make_progress(index: int) -> Callable[[float], None]:
        def _progress(percent: float) -> None:
            with progress_lock:
                per_file_percent[index] = percent
                if on_progress is not None:
                    on_progress(sum(per_file_percent) / len(files))

        return _progress

    reports: list[tuple[int, VideoIntegrityReport]] = []
    first_cancelled: Optional[OperationCancelled] = None
    max_workers = min(_MAX_CONCURRENT_DECODES, len(files))
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_index = {
            executor.submit(
                verify_video_file, str(file),
                on_progress=make_progress(index) if on_progress else None, cancel_event=cancel_event,
            ): index
            for index, file in enumerate(files)
        }
        for future in as_completed(future_to_index):
            index = future_to_index[future]
            try:
                reports.append((index, future.result()))
            except OperationCancelled as exc:
                if first_cancelled is None:
                    first_cancelled = exc

    if first_cancelled is not None:
        raise first_cancelled
    return reports
