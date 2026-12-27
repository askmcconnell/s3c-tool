#!/usr/bin/env python3
"""Push changed reference rows to the S3C WordPress API, then re-match unknowns.

Usage: wp_push.py <db_path> <watermark_file>
Env:   S3C_WP_BASE, WP_PROCESS_SECRET
"""
import http.client, json, os, sqlite3, sys, time, urllib.error, urllib.request
from datetime import datetime, timezone

BATCH = 250
db_path, mark_path = sys.argv[1], sys.argv[2]
base   = os.environ['S3C_WP_BASE'].rstrip('/')
secret = os.environ.get('WP_PROCESS_SECRET', '')
if not secret:
    sys.exit('WP_PROCESS_SECRET not set')


def call(path, payload=None):
    req = urllib.request.Request(
        base + path,
        data=json.dumps(payload).encode() if payload is not None else None,
        headers={'Content-Type': 'application/json', 'X-S3C-Secret': secret})
    for attempt in range(4):    # Pi is on flaky Wi-Fi; both calls are safe to repeat
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as e:
            if e.code < 500 or attempt == 3:
                raise
        except (OSError, http.client.HTTPException):
            if attempt == 3:
                raise
        time.sleep(5 * (attempt + 1))


try:
    since = open(mark_path).read().strip()
except FileNotFoundError:
    since = ''          # first run: send everything
started = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()

conn = sqlite3.connect(db_path)
conn.row_factory = sqlite3.Row
rows = [dict(r) for r in conn.execute("""
    SELECT lookup_key, software_name, vendor, version, platform,
           eol_status, eol_date, latest_version, latest_source_url,
           confidence, source AS ref_source, notes, checked_at, expires_at,
           cve_count, cve_critical, cve_high, cve_medium, cve_low, cve_checked_at
    FROM s3c_reference
    WHERE eol_status != 'unknown' AND (checked_at >= ? OR cve_checked_at >= ?)
    ORDER BY id
""", (since, since))]
conn.close()

try:
    imported = skipped = 0
    for i in range(0, len(rows), BATCH):
        r = call('/admin/reference/import', rows[i:i + BATCH])
        imported += r.get('imported', 0)
        skipped  += r.get('skipped', 0)
    print(f"WP import: {imported} imported, {skipped} skipped (since {since or 'beginning'})")
    if skipped:
        sys.exit('Some rows were rejected; watermark not advanced')
    with open(mark_path, 'w') as f:
        f.write(started)

    # Re-match inventory rows still marked unknown against the updated reference
    after = checked = resolved = 0
    for _ in range(100):
        r = call(f'/reenrich?after_id={after}')
        checked  += r['checked']
        resolved += r['resolved']
        if not r['checked']:
            break
        after = r['last_id']
    print(f"WP re-match: {checked} checked, {resolved} resolved, {r['remaining']} still unknown")
except Exception as e:
    sys.exit(f'WP push error: {e}')
