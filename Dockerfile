# Image unique "tout-en-un" : l'API sert aussi le frontend builde (cf.
# nfogen/api.py, NFOGEN_FRONTEND_DIST) -- pas de nginx, pas de
# docker-compose, un seul conteneur a lancer pour avoir l'app complete.

FROM node:22-slim AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim

# libmediainfo0v5 : dependance systeme requise par pymediainfo pour
# l'extraction video/audio (cf. README.md, section Installation).
# ffmpeg : verification approfondie du fichier avant un upload direct
# (nfogen/video_integrity.py, AUTOMATION.md sous-projet 7) -- decodage
# reel du flux, pas seulement les metadonnees du conteneur.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libmediainfo0v5 ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md ./
COPY nfogen ./nfogen
RUN pip install --no-cache-dir ".[api]"

COPY --from=frontend-build /app/frontend/dist ./frontend_dist
ENV NFOGEN_FRONTEND_DIST=/app/frontend_dist

# Utilisateur non privilegie : par defaut Docker execute CMD en root dans le
# conteneur, sans rapport avec les droits sur l'hote mais qui maximise quand
# meme l'impact d'une eventuelle execution de code dans le processus (RCE
# applicative, faille dans une dependance...). Pas de home/shell de connexion
# necessaire, comme l'utilisateur systeme dedie de scripts/install.sh.
RUN useradd --system --no-create-home --shell /usr/sbin/nologin nfogen \
    && chown -R nfogen:nfogen /app

# Donnees persistantes (base SQLite nfogen.db, dossier staging/) : monter un
# volume ici, ex. `-v nfogen-data:/data`.
ENV NFOGEN_DATA_DIR=/data
RUN mkdir -p /data && chown nfogen:nfogen /data
VOLUME /data
USER nfogen

EXPOSE 8000
CMD ["uvicorn", "nfogen.api:app", "--host", "0.0.0.0", "--port", "8000"]
