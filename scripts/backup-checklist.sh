#!/usr/bin/env bash
# Weekly-friendly backup checklist for memory (Mongo + R2).
# Does not store secrets; prints commands to run with your credentials.
set -euo pipefail

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
OUT_DIR="${MEMORY_BACKUP_DIR:-$HOME/memory-backups/$STAMP}"
PUBLIC_BASE="${MEMORY_PUBLIC_BASE_URL:-https://llmcontext.duckdns.org}"

echo "=== memory backup checklist ($STAMP) ==="
echo "Output dir suggestion: $OUT_DIR"
echo
echo "1) MongoDB Atlas (search index)"
echo "   # Using Atlas UI: Clusters → … → Download dump / Export"
echo "   # Or mongodump (set URI yourself; do not commit it):"
echo "   mkdir -p \"$OUT_DIR/mongo\""
echo "   mongodump --uri=\"\$MONGODB_URI\" --out=\"$OUT_DIR/mongo\""
echo
echo "2) Cloudflare R2 (markdown content)"
echo "   # Enable bucket versioning in Cloudflare dashboard (one-time)."
echo "   # Sync with rclone or wrangler if configured:"
echo "   # rclone sync r2:llm-memory \"$OUT_DIR/r2\""
echo
echo "3) Config + tokens (on the host)"
echo "   # From the memory host (a1-watcher):"
echo "   tar czf \"$OUT_DIR/config.tgz\" -C \"\$HOME/.config\" memory"
echo "   # Includes config.toml, creds.db (tokens/OAuth/users are in Mongo) — keep offline/encrypted."
echo
echo "4) Smoke-test after restore"
echo "   curl -fsS \"$PUBLIC_BASE/api/health\""
echo "   curl -fsS -H \"Authorization: Bearer \$MEMORY_API_TOKEN\" \"$PUBLIC_BASE/api/stats\""
echo
echo "5) Record"
echo "   echo \"backup $STAMP notes:\" >> \"$HOME/memory-backups/BACKUP_LOG.txt\""
echo
echo "Done (checklist only — no data was modified)."
