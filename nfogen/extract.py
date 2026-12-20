"""Extraction des metadonnees depuis les fichiers/dossiers sources.

Chaque fonction renvoie des donnees brutes/normalisees ; la mise en forme
finale est laissee aux profils (voir profiles/). On separe ainsi l'extraction
(ce qu'on lit) du rendu (comment on l'ecrit), ce qui garde le coeur modulaire.
"""
from __future__ import annotations

import contextlib
import re
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

from . import formats, mediainfo_cache

AUDIO_EXTS = {".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wma", ".alac"}
VIDEO_EXTS = {".mkv", ".mp4", ".avi", ".m2ts", ".ts", ".mov", ".wmv", ".m4v"}

_COMPLETE_NAME_RE = re.compile(r"^(Complete name\s*:\s*).*$", re.MULTILINE)


def _needs_full_scan(mi: Any) -> bool:
    """Vrai si le resultat d'une analyse RAPIDE de MediaInfo ne fournit pas
    encore tout ce dont extract_video_text/extract_video_metadata ont
    besoin sur la piste video -- decide s'il faut escalader vers une
    analyse COMPLETE (parse_speed=1.0). Verifie le debit ET la frequence
    d'images (pas seulement le debit) : un clip court ou un encodage
    inhabituel peut laisser l'un ou l'autre incomplet en analyse rapide,
    meme quand le debit seul est deja present."""
    video = next((t for t in mi.tracks if t.track_type == "Video"), None)
    if video is None:
        return True
    return not (video.bit_rate and video.frame_rate)


def _parse_xml(path: str, parse_speed: float) -> str:
    """Sortie MediaInfo brute (XML) : `MediaInfo(xml)` redonne exactement
    l'objet que `MediaInfo.parse(path, parse_speed=...)` aurait renvoye."""
    from pymediainfo import MediaInfo

    return MediaInfo.parse(path, output="OLDXML", parse_speed=parse_speed)


def _mediainfo_from_xml(xml: str) -> Any:
    from pymediainfo import MediaInfo

    return MediaInfo(xml)


def _parse_text(path: str, parse_speed: float, full: bool) -> str:
    """Sortie texte MediaInfo, fins de ligne normalisees, "Complete name"
    NON reduit (voir _reduce_complete_name)."""
    from pymediainfo import MediaInfo

    text = MediaInfo.parse(path, output="", full=full, parse_speed=parse_speed)
    if not isinstance(text, str):
        text = str(text)
    return text.replace("\r\n", "\n").strip("\n") + "\n"


def _reduce_complete_name(text: str, source: Path) -> str:
    """"Complete name" reduit au seul nom du fichier lu (jamais le chemin
    local complet)."""
    return _COMPLETE_NAME_RE.sub(lambda m: f"{m.group(1)}{source.name}", text, count=1)


def _choose_xml(path: str, *, allow_full: bool = True, quick: bool = True) -> tuple[str, str]:
    """Analyse RAPIDE d'abord (parse_speed=0.5, defaut pymediainfo), puis
    COMPLETE (1.0) seulement si la piste video n'a pas encore son debit et
    sa frequence d'images, ou si l'analyse rapide echoue (mode moins robuste
    sur certains fichiers). Un fichier CRF (HandBrake) a plusieurs pistes
    audio n'a pas de "Bit rate" video en analyse partielle, alors que C411
    lit ce champ dans le .nfo ; forcer l'analyse complete a chaque fois
    relisait en revanche chaque fichier en entier (plusieurs minutes sur un
    NAS). Renvoie (xml, "quick" | "full" | "partial").

    `allow_full=False` (analyse de fond) : une analyse rapide incomplete est
    gardee telle quelle ("partial") ; la conformite encadre alors le debit
    video avec le debit total du fichier. Seul un echec de l'analyse rapide
    passe encore a l'analyse complete. `quick=False` : directement l'analyse
    complete (completer une analyse "partial")."""
    if quick:
        try:
            xml = _parse_xml(path, 0.5)
            if not _needs_full_scan(_mediainfo_from_xml(xml)):
                return xml, "quick"
            if not allow_full:
                return xml, "partial"
        except Exception:
            pass
    return _parse_xml(path, 1.0), "full"


def _summary(meta: dict[str, Any], mi: Any) -> dict[str, Any]:
    general = next((t for t in mi.tracks if t.track_type == "General"), None)
    duration = getattr(general, "duration", None) if general is not None else None
    try:
        duration_ms = int(float(duration)) if duration is not None else None
    except (TypeError, ValueError):
        duration_ms = None
    return {
        "video_width": meta.get("video_width"),
        "video_height": meta.get("video_height"),
        "video_format": meta.get("video_format"),
        "video_bit_rate": meta.get("video_bit_rate"),
        "frame_rate": meta.get("frame_rate"),
        "hdr_format": meta.get("hdr_format"),
        "audio_formats": [t.get("codec") for t in meta.get("audio_tracks", [])],
        "audio_languages": meta.get("audio_languages"),
        "subtitle_languages": meta.get("subtitle_languages"),
        "duration_ms": duration_ms,
    }


def _text_speed(scan_mode: str) -> float:
    return 1.0 if scan_mode == "full" else 0.5


def _fresh_analysis(
    source: Path, need_text: bool, *, allow_full: bool = True, quick: bool = True,
) -> mediainfo_cache.Entry:
    path = str(source)
    xml, mode = _choose_xml(path, allow_full=allow_full, quick=quick)
    text = _parse_text(path, _text_speed(mode), False) if need_text else None
    return mediainfo_cache.Entry(
        path=path, fingerprint=mediainfo_cache.Fingerprint(source.name, -1, -1),
        scan_mode=mode, xml=xml, text=text, analyzed_at=0.0, error=None, stale=False,
    )


def analyze_file(
    source: Path, *, force: bool = False, background: bool = False, need_text: bool = False,
) -> mediainfo_cache.Entry:
    """Analyse MediaInfo d'un fichier video, servie par le cache si le
    fichier n'a pas change (meme nom, taille et date), sinon refaite puis
    conservee. `force` ignore le cache. Une analyse de premier plan
    (`background=False`) met l'analyse de fond en attente le temps qu'elle
    dure. Fichier inaccessible au `stat()` : analyse directe, sans cache.

    `need_text` : produit aussi la sortie texte (.nfo). Sans lui, seule
    l'analyse structuree est faite : l'apercu ne paie pas une deuxieme
    lecture du fichier ; le texte est produit a la premiere demande, a la
    meme vitesse que l'analyse retenue, puis conserve.

    L'analyse de fond non demandee (`background` sans `force`) ne relit
    jamais un fichier en entier : sans debit video en analyse rapide, elle
    garde une analyse "partial". Toute autre analyse la complete."""
    source = Path(source)
    path = str(source)
    fp = mediainfo_cache.fingerprint_of(source)
    guard = contextlib.nullcontext() if background else mediainfo_cache.foreground()
    allow_full = force or not background
    complete_partial = False
    if fp is not None and not force:
        cached = mediainfo_cache.lookup(path, fp)
        complete_partial = cached is not None and cached.scan_mode == "partial" and allow_full
        if cached is not None and not complete_partial:
            if cached.text is not None or not need_text:
                return cached
            with guard:
                text = _parse_text(path, _text_speed(cached.scan_mode), False)
            mediainfo_cache.set_text(cached.path, text)
            return replace(cached, text=text)
    with guard:
        try:
            entry = _fresh_analysis(source, need_text, allow_full=allow_full, quick=not complete_partial)
        except Exception as exc:
            if fp is not None:
                mediainfo_cache.mark_error(
                    path, fp, f"Analyse MediaInfo impossible ({type(exc).__name__}) : {source.name}"
                )
            raise
    if fp is not None:
        mi = _mediainfo_from_xml(entry.xml)
        mediainfo_cache.store(
            path, fp, scan_mode=entry.scan_mode, xml=entry.xml, text=entry.text,
            summary=_summary(_metadata_from_mediainfo(mi, source), mi),
            facts=facts_from_mediainfo(mi, source),
        )
    return entry


def _video_files(source: Path) -> list[Path]:
    return sorted(p for p in source.iterdir() if p.suffix.lower() in VIDEO_EXTS)


def extract_video_text(source: Path, *, full: bool = False) -> str:
    """Sortie texte MediaInfo d'un fichier video ; "Complete name" reduit au
    seul nom de fichier (jamais le chemin local complet). Necessite libmediainfo.
    `full=True` (option de profil, rare) : analyse directe, hors cache."""
    source = Path(source)
    if not source.is_file():
        raise FileNotFoundError(f"Fichier introuvable : {source}")
    if full:
        xml, mode = _choose_xml(str(source))
        text = _parse_text(str(source), 1.0 if mode == "full" else 0.5, True)
    else:
        text = analyze_file(source, need_text=True).text or ""
    return _reduce_complete_name(text, source)


def extract_video_dir_text(source: Path, *, full: bool = False) -> str:
    """Concatene la sortie MediaInfo de chaque video d'un dossier (pack saison)."""
    source = Path(source)
    files = _video_files(source)
    if not files:
        raise ValueError(f"Aucun fichier video trouve dans : {source}")
    return "\n".join(extract_video_text(p, full=full) for p in files)


def extract_video_metadata(source: Path) -> dict[str, Any]:
    """Donnees video structurees (MediaInfo), utilisees par les validateurs
    de profil (cross-check release_name/fichier) et `name_proposal`."""
    source = Path(source)
    return _metadata_from_mediainfo(_mediainfo_from_xml(analyze_file(source).xml), source)


def _int(value: Any) -> Optional[int]:
    try:
        return int(float(str(value).split("/")[0].strip()))
    except (TypeError, ValueError):
        return None


_DV_PROFILE = re.compile(r"dv[a-z]{2}\.(\d{2})")


def facts_from_mediainfo(mi: Any, source: Path) -> dict[str, Any]:
    """Faits techniques utiles a la conformite tracker (nfogen/conformity.py),
    stockes avec l'analyse. Une valeur absente reste None (jamais devinee)."""
    video = next((t for t in mi.tracks if t.track_type == "Video"), None)
    general = next((t for t in mi.tracks if t.track_type == "General"), None)
    dv_match = _DV_PROFILE.search(str(getattr(video, "hdr_format_profile", None) or "")) if video else None

    def v(name: str) -> Any:
        return getattr(video, name, None) if video is not None else None

    return {
        "video_format": v("format"),
        "width": _int(v("width")),
        "height": _int(v("height")),
        "video_bit_rate": _int(v("bit_rate")),
        # Debit total (taille / duree) : borne haute du debit video quand
        # l'analyse rapide ne donne pas ce dernier (voir conformity.py).
        "overall_bit_rate": _int(getattr(general, "overall_bit_rate", None)) if general is not None else None,
        "encoder": v("writing_library") or v("encoded_library_name") or None,
        "reencoded": bool(v("encoding_settings")),
        "container": source.suffix.lstrip(".").upper() or None,
        "hdr_format": v("hdr_format") or None,
        "dv_profile": int(dv_match.group(1)) if dv_match else None,
        "audio": [
            {"language": t.language or None, "channels": _int(t.channel_s), "codec": t.format or None,
             "bit_rate": _int(t.bit_rate)}
            for t in mi.tracks if t.track_type == "Audio"
        ],
        "subtitles": [
            {"language": t.language or None, "forced": getattr(t, "forced", None) == "Yes"}
            for t in mi.tracks if t.track_type == "Text"
        ],
    }


def facts_from_xml(xml: str, path: str) -> dict[str, Any]:
    """Faits recalcules depuis une analyse deja stockee (aucune lecture du
    fichier video)."""
    return facts_from_mediainfo(_mediainfo_from_xml(xml), Path(path))


def _metadata_from_mediainfo(mi: Any, source: Path) -> dict[str, Any]:
    video = next((t for t in mi.tracks if t.track_type == "Video"), None)
    general = next((t for t in mi.tracks if t.track_type == "General"), None)
    frame_rate = None
    if video is not None and video.frame_rate:
        try:
            frame_rate = float(video.frame_rate)
        except (TypeError, ValueError):
            frame_rate = None
    return {
        "video_height": video.height if video is not None else None,
        "video_width": video.width if video is not None else None,
        "video_format": video.format if video is not None else None,
        # Debit de la piste video seule (pas le debit global General, qui
        # inclut l'audio et fausserait l'heuristique upscale bits-par-pixel).
        # Absent sur certains conteneurs -- reste None plutot que devine.
        "video_bit_rate": video.bit_rate if video is not None else None,
        "frame_rate": frame_rate,
        "audio_languages": [t.language for t in mi.tracks if t.track_type == "Audio"],
        "subtitle_languages": [t.language for t in mi.tracks if t.track_type == "Text"],
        "general_title": getattr(general, "title", None) if general is not None else None,
        # Template C411 perso avec
        # {{CONTAINER}}/{{HDR}} : conteneur derive de l'EXTENSION du
        # fichier (fiable, jamais ambigu -- contrairement au champ
        # MediaInfo General.format, qui donne un nom long type
        # "Matroska"). `hdr_format` : best-effort, `None` si absent
        # (contenu SDR, ou version de MediaInfo qui ne l'expose pas).
        "container": source.suffix.lstrip(".").upper() or None,
        "hdr_format": (getattr(video, "hdr_format", None) or None) if video is not None else None,
        # Reglages d'encodeur (x264/x265 "Encoding settings") presents dans la
        # piste video : le fichier est un REENCODAGE, pas un WEB-DL untouched.
        "video_reencoded": bool(getattr(video, "encoding_settings", None)) if video is not None else False,
        # Detail par piste (tableau BBCode
        # audio/sous-titres avec canaux/codec/debit/sample rate, voir
        # upload_prep.py) -- vient s'ajouter a audio_languages/
        # subtitle_languages ci-dessus (toujours presents, utilises
        # ailleurs), sans les remplacer.
        "audio_tracks": [
            {
                "language": t.language,
                "channels": t.channel_s,
                "title": getattr(t, "title", None),
                "codec": t.format,
                "commercial": getattr(t, "format_commercial_if_any", None),
                "bit_rate_kbps": round(int(t.bit_rate) / 1000) if t.bit_rate else None,
                "sampling_khz": round(int(t.sampling_rate) / 1000, 1) if t.sampling_rate else None,
            }
            for t in mi.tracks if t.track_type == "Audio"
        ],
        # Exigence de moderation C411 :
        # "0/3 pistes conformes" -- le tableau BBCode genere ne montrait ni
        # le format de piste (SRT/ASS/PGS/Timed Text/...) ni un "Forced"
        # fiable. Le champ structurel MediaInfo `Forced` s'est revele NON
        # fiable sur ces fichiers reels : les 3 pistes valaient toutes
        # `Forced=No`, alors que leur `Title` disait explicitement
        # "French (Forced)" / "French (Forced Narrative)" / "English (CC)"
        # -- certains outils d'encodage (ici HandBrake) n'ecrivent la
        # nature de la piste que dans le titre libre, jamais dans le flag
        # structurel. `title` est donc capture ici en plus de `forced`,
        # pour que la classification finale (voir
        # upload_prep._classify_subtitle_type) puisse s'y rabattre.
        "subtitle_tracks": [
            {
                "language": t.language,
                "format": t.format,
                "forced": getattr(t, "forced", None) == "Yes",
                "title": getattr(t, "title", None),
            }
            for t in mi.tracks if t.track_type == "Text"
        ],
    }


def extract_video_dir_metadata(source: Path) -> list[dict[str, Any]]:
    """Comme `extract_video_metadata`, pour chaque fichier d'un pack saison
    (chaque dict a en plus une cle 'name')."""
    source = Path(source)
    out = []
    for p in _video_files(source):
        meta = extract_video_metadata(p)
        meta["name"] = p.name
        out.append(meta)
    return out


def _audio_track_info(path: Path) -> dict[str, Any]:
    """Tags + duree d'un fichier audio via mutagen (best effort)."""
    from mutagen import File as MutagenFile

    info: dict[str, Any] = {
        "path": path,
        "size": path.stat().st_size,
        "duration": 0.0,
        "artist": None,
        "title": None,
        "track_no": None,
    }
    try:
        mf = MutagenFile(str(path), easy=True)
    except Exception:
        mf = None
    if mf is not None:
        if getattr(mf, "info", None) is not None:
            info["duration"] = float(getattr(mf.info, "length", 0.0) or 0.0)
        tags = getattr(mf, "tags", None) or {}

        def first(key: str):
            val = tags.get(key)
            if isinstance(val, list):
                return val[0] if val else None
            return val

        info["artist"] = first("artist")
        info["title"] = first("title")
        tn = first("tracknumber")
        if tn:
            try:
                info["track_no"] = int(str(tn).split("/")[0])
            except ValueError:
                pass
    if not info["title"]:
        info["title"] = path.stem
    return info


def extract_album(source: Path) -> dict[str, Any]:
    """Contexte d'un album audio (artiste, tracklist, taille/duree totales...)."""
    source = Path(source)
    files = sorted(
        (p for p in source.iterdir() if p.suffix.lower() in AUDIO_EXTS),
        key=lambda p: p.name,
    ) if source.is_dir() else [source]
    if not files:
        raise ValueError(f"Aucun fichier audio trouve dans : {source}")

    tracks_raw = [_audio_track_info(p) for p in files]
    tracks_raw.sort(key=lambda t: (t["track_no"] is None, t["track_no"], t["path"].name))

    tech = _audio_tech(files[0])

    total_size = sum(t["size"] for t in tracks_raw)
    total_duration = sum(t["duration"] for t in tracks_raw)

    tracklist = []
    for i, t in enumerate(tracks_raw, start=1):
        artist = t["artist"] or tech.get("album_artist") or ""
        name = f"{artist} - {t['title']}" if artist else t["title"]
        tracklist.append(
            {
                "index": i,
                "name": name,
                "title": t["title"],
                "artist": artist,
                "size": t["size"],
                "duration": t["duration"],
            }
        )

    return {
        "artist": tech.get("album_artist") or (tracks_raw[0]["artist"] or ""),
        "album": tech.get("album") or source.name,
        "genre": tech.get("genre") or "",
        "year": tech.get("year") or "",
        "codec": tech.get("codec") or "",
        "format": tech.get("format") or "",
        "overall_bit_rate": tech.get("bit_rate") or "",
        "bit_rate_mode": tech.get("bit_rate_mode") or "",
        "channel": tech.get("channel") or "",
        "quality": tech.get("quality") or "",
        "writing_library": tech.get("writing_library") or "undefined",
        "encoding_settings": tech.get("encoding_settings") or "undefined",
        "tracklist": tracklist,
        "total_size": total_size,
        "total_duration": total_duration,
        "playing_time": formats.mmss(total_duration),
    }


def _audio_tech(path: Path) -> dict[str, Any]:
    """Detail technique audio via MediaInfo (codec, debit, canaux...)."""
    try:
        from pymediainfo import MediaInfo

        # Analyse rapide (defaut pymediainfo) : un fichier audio n'a pas de
        # piste Video a isoler, l'analyse complete (voir extract_video_text)
        # n'a jamais ete pertinente ici.
        mi = MediaInfo.parse(str(path), parse_speed=0.5)
    except Exception:
        return {}
    g = next((t for t in mi.tracks if t.track_type == "General"), None)
    a = next((t for t in mi.tracks if t.track_type == "Audio"), None)
    out: dict[str, Any] = {}
    if g is not None:
        out["album"] = g.album
        out["album_artist"] = g.album_performer or g.performer
        out["genre"] = g.genre
        out["year"] = g.recorded_date or g.tagged_date
        out["overall"] = g.overall_bit_rate
    if a is not None:
        out["codec"] = a.format
        out["format"] = " / ".join(
            x for x in [a.format, a.format_version, a.format_profile] if x
        )
        out["bit_rate"] = f"{int(a.bit_rate) // 1000} kb/s" if a.bit_rate else ""
        out["bit_rate_mode"] = a.bit_rate_mode
        ch = f"{a.channel_s} channels" if a.channel_s else ""
        sr = f"{float(a.sampling_rate) / 1000:.1f} kHz" if a.sampling_rate else ""
        bd = f"{a.bit_depth} bits" if a.bit_depth else ""
        out["channel"] = " / ".join(x for x in [ch, sr, bd] if x)
        out["quality"] = a.compression_mode
        out["writing_library"] = a.writing_library
        out["encoding_settings"] = a.encoding_settings
    return {k: v for k, v in out.items() if v}


def scan_files(source: Path) -> dict[str, Any]:
    """Infos generiques d'un fichier/dossier : nombre, taille totale, formats."""
    source = Path(source)
    if source.is_dir():
        files = [p for p in source.rglob("*") if p.is_file()]
    else:
        files = [source]
    total = sum(p.stat().st_size for p in files)
    formats_set = sorted({p.suffix.lstrip(".").upper() for p in files if p.suffix})
    return {
        "file_count": len(files),
        "total_size": total,
        "total_size_bin": formats.human_size_bin(total),
        "total_size_dec": formats.human_size_dec(total),
        "formats": formats_set,
        "format": " et ".join(formats_set),
    }
