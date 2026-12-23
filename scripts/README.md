# Training environment refresh

Staff practise on a copy of the portal that runs the same code as production
but against its own database and media. `refresh-training.sh` makes that copy
(current rosters, documents, committees) without ever writing to the live
systems.

## Files

| File | Purpose |
|---|---|
| `refresh-training.sh` | The refresh itself. Dry run unless `--apply`. |
| `training.env.example` | Copy to `training.env` (git-ignored) on the training host. |
| `training.allowlist` | Independent declaration of the training DB and media root. |
| `anonymise-training.sql` | Optional scrubbing applied to the restored copy. |
| `training.cron` | Nightly 03:30 schedule with `flock`. |
| `retention.cron` | Weekly Monday 07:00 archive-retention reminder. |

## The safety model

The script refuses to run unless **all** of these hold:

1. The target env file's own `ECOP_ENV` is `staging` or `training` — never
   `production`.
2. `training.allowlist` names the same database, host and media directory.
3. Training and production are not the same database, host or media directory.
4. There is enough free disk space for the dump.
5. A restore only lands in a **scratch** database, which is verified
   (`django_migrations` populated, users and documents present) before it is
   swapped in. The previous training database is kept as
   `<db>_pre_refresh_<timestamp>`.
6. Any failure — including Ctrl-C — drops the scratch database. Production is
   never written to; only `pg_dump` touches it.

Nothing is changed without `--apply`.

## Running it

```bash
# On the training host, first time
cp scripts/training.env.example scripts/training.env   # fill in the values
$EDITOR scripts/training.allowlist                     # name the target explicitly

# Every time
scripts/refresh-training.sh --config scripts/training.env           # dry run
scripts/refresh-training.sh --config scripts/training.env --apply
```

## Personal data

Without `ANONYMISE_SQL` the training copy holds real staff emails and mobile
numbers. Point `ANONYMISE_SQL=scripts/anonymise-training.sql` at the bundled
scrubber (fake emails, fake mobile numbers) and restrict access to the training
host either way. Complaint and service-request records are **not** copied:
those live in the CCMS, which training cannot write to.

## Rollback

```bash
# List kept copies
psql -h <training host> -U <user> -d postgres -Atc \
  "SELECT datname FROM pg_database WHERE datname LIKE 'ecop_training_pre_refresh_%' ORDER BY 1 DESC"
# Swap one back (stop the training backend first)
ALTER DATABASE "ecop_training" RENAME TO "ecop_training_broken";
ALTER DATABASE "<chosen backup>" RENAME TO "ecop_training";
```
