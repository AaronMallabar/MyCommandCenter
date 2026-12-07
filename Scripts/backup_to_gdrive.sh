#!/usr/bin/env bash
set -euo pipefail

# Daily backup of MyCommandCenter/data/ to Google Drive via rclone.
# Configure rclone once on the Oracle VM with: rclone config (remote name: gdrive)
# Example cron (daily at 3:15 AM):
#   15 3 * * * /bin/bash /home/ubuntu/MyCommandCenter/Scripts/backup_to_gdrive.sh

APP_DIR="${APP_DIR:-/home/ubuntu/MyCommandCenter}"
RCLONE_REMOTE="${RCLONE_REMOTE:-gdrive}"
RCLONE_DEST="${RCLONE_DEST:-MyCommandCenterBackups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
LOG_FILE="${LOG_FILE:-$APP_DIR/data/backup.log}"

mkdir -p "$APP_DIR/data"

log() {
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] $*" | tee -a "$LOG_FILE"
}

if ! command -v rclone >/dev/null 2>&1; then
    log "ERROR: rclone is not installed. Install with: sudo apt-get update && sudo apt-get install -y rclone"
    exit 1
fi

if ! rclone listremotes | grep -qx "${RCLONE_REMOTE}:"; then
    log "ERROR: rclone remote '${RCLONE_REMOTE}:' not configured. Run 'rclone config' first."
    exit 1
fi

if [ ! -d "$APP_DIR/data" ]; then
    log "ERROR: $APP_DIR/data does not exist."
    exit 1
fi

TIMESTAMP="$(date '+%Y-%m-%d_%H-%M-%S')"
ARCHIVE_NAME="mycommandcenter-data-${TIMESTAMP}.tar.gz"
TMP_ARCHIVE="/tmp/${ARCHIVE_NAME}"

cleanup() {
    rm -f "$TMP_ARCHIVE"
}
trap cleanup EXIT

log "Starting backup of $APP_DIR/data -> ${RCLONE_REMOTE}:${RCLONE_DEST}/${ARCHIVE_NAME}"

tar -czf "$TMP_ARCHIVE" \
    -C "$APP_DIR" \
    --exclude="data/update.log" \
    --exclude="data/backup.log" \
    data

ARCHIVE_SIZE="$(du -h "$TMP_ARCHIVE" | cut -f1)"
rclone copy "$TMP_ARCHIVE" "${RCLONE_REMOTE}:${RCLONE_DEST}/"
log "Uploaded ${ARCHIVE_NAME} (${ARCHIVE_SIZE}) to ${RCLONE_REMOTE}:${RCLONE_DEST}/"

# Prune remote backups older than RETENTION_DAYS
rclone delete "${RCLONE_REMOTE}:${RCLONE_DEST}" \
    --min-age "${RETENTION_DAYS}d" \
    --include "mycommandcenter-data-*.tar.gz"
log "Backup complete (retention: ${RETENTION_DAYS} days)."
