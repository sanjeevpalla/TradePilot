# The backup container: the database's own image (matching pg_dump / pg_restore) plus rclone for the
# off-site copy (scripts/pg_backup.py). rclone is a single static binary.
FROM rclone/rclone:1.76.1 AS rclone

FROM timescale/timescaledb-ha:pg16
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
