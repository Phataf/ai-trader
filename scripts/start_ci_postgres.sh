#!/usr/bin/env bash
# Base PostgreSQL jetable de la CI, sans aucun mot de passe : authentification locale « trust », écoute sur 127.0.0.1.
#
# Même image officielle que le poste (ops/dev/docker-compose.yml), prise au premier de trois dépôts publics qui la
# sert. L'empreinte est la même partout : docker refuse un contenu différent. Les dépôts limitent les téléchargements
# par adresse, et les machines de GitHub partagent les leurs : changer de dépôt aide là où réessayer échoue.
# Aucun dépôt ne répond, ou la base ne démarre pas : le job échoue.
set -euo pipefail

readonly DIGEST=sha256:f9a7b9ebf6f56201f949db745e47bc423c0f0f8294bafe991cc10bf74b029657 # postgres:16.15
readonly NAME=traderia-ci-pg
readonly SOURCES=(
  public.ecr.aws/docker/library/postgres
  mirror.gcr.io/library/postgres
  docker.io/library/postgres
)

pull() {
  local round source
  for round in 1 2; do
    for source in "${SOURCES[@]}"; do
      if timeout 180 docker pull --quiet "$source@$DIGEST" >&2; then
        echo "$source@$DIGEST"
        return 0
      fi
      echo "::warning::image PostgreSQL non servie par $source (tour $round)" >&2
    done
    sleep "${PULL_PAUSE_SECONDS:-20}"
  done
  echo "::error::image PostgreSQL non servie par les trois dépôts" >&2
  return 1
}

image=$(pull)
echo "Image utilisée : $image"
docker run -d --name "$NAME" -e POSTGRES_HOST_AUTH_METHOD=trust -e TZ=UTC -p 127.0.0.1:5432:5432 "$image"
for _ in $(seq 1 60); do
  docker exec "$NAME" pg_isready -U postgres -h 127.0.0.1 && break
  sleep 1
done
docker exec "$NAME" pg_isready -U postgres -h 127.0.0.1
echo "TRADERIA_TEST_PG_CONTAINER=$NAME" >>"$GITHUB_ENV"
