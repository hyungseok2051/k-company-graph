#!/bin/sh
# K-Company Graph container entrypoint.
#
# Why this exists: Render (and Railway/Fly) mount a persistent disk *over* the
# path prepared at build time. The mount is owned by root, so the image's
# `USER kcg` process cannot create /data/kcg.db — SQLite then fails on first
# write. Start as root, fix ownership of the two writable paths, and drop to the
# unprivileged `kcg` user before uvicorn is exec'd.
#
# Paths are overridable so the free-tier blueprint (no disk, ephemeral /tmp)
# and the paid blueprint (1 GB disk at /data) share the same image.
set -eu

DATA_DIR="${KCG_DATA_DIR:-/data}"
RUN_DIR="${KCG_RUN_DIR:-/tmp/kcg}"

if [ "$(id -u)" = "0" ]; then
  mkdir -p "$DATA_DIR" "$RUN_DIR" 2>/dev/null || true
  chown -R kcg:kcg "$DATA_DIR" "$RUN_DIR" 2>/dev/null ||
    echo "[entrypoint] warning: could not chown $DATA_DIR / $RUN_DIR" >&2

  if command -v setpriv >/dev/null 2>&1; then
    exec setpriv --reuid=kcg --regid=kcg --clear-groups "$@"
  fi
  echo "[entrypoint] warning: setpriv not available; starting as root" >&2
fi

exec "$@"
