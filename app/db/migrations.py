"""Numbered database migrations.

`MIGRATIONS` lists the steps in order; each runs once, and its number is recorded in `schema_migrations`. The API and the
watcher both start up and migrate, so everything runs in one transaction that first takes a database lock: the second
process waits, then finds the steps done. A step that fails rolls back with the rest and is not recorded, so the next
start tries again.

To change the schema, add a step at the end (the next number); never edit one that has been released.
"""

import logging
from dataclasses import dataclass

import psycopg

log = logging.getLogger(__name__)

# An arbitrary number all processes of this app use for the lock.
LOCK_KEY = 7_426_190_001

# Step 1 is the schema as it grew before there were numbered steps: the tables, and the changes that moved old databases
# to their current shape (some drop what older versions kept). Every statement is safe to run on a database of any of
# those ages, which is how it ran on every start; now it runs once, and a database that already has the tables just
# records step 1.
BASELINE = (
    """
    CREATE TABLE IF NOT EXISTS users (
        id BIGSERIAL PRIMARY KEY,
        site_username TEXT NOT NULL UNIQUE,
        token_hash TEXT NOT NULL UNIQUE,
        token_expires_at TIMESTAMPTZ,
        cookies_enc BYTEA,
        password_enc BYTEA,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    # Tokens used to last forever. Databases created before that get the column here; rows without an expiry are
    # treated as expired, so those students log in once.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_expires_at TIMESTAMPTZ",
    # Databases created before the password was stored at login get the column here.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_enc BYTEA",
    # One row per signed-in device. Tokens used to live on the user (one at a time, so a login on one device ended the
    # session on the others). Existing tokens are moved here, then cleared from the user. Runs on every start; does
    # nothing once moved.
    """
    CREATE TABLE IF NOT EXISTS sessions (
        id BIGSERIAL PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        token_hash TEXT NOT NULL UNIQUE,
        expires_at TIMESTAMPTZ NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX IF NOT EXISTS sessions_user_id ON sessions (user_id)",
    "ALTER TABLE users ALTER COLUMN token_hash DROP NOT NULL",
    """
    INSERT INTO sessions (user_id, token_hash, expires_at)
        SELECT id, token_hash, token_expires_at FROM users WHERE token_hash IS NOT NULL AND token_expires_at IS NOT NULL
        ON CONFLICT DO NOTHING
    """,
    "UPDATE users SET token_hash = NULL, token_expires_at = NULL WHERE token_hash IS NOT NULL",
    # Sessions now hold a rotating refresh token (kept in an httpOnly cookie) instead of the API token itself. Tokens
    # from before cannot become cookies, so those sessions are ended once, the first time this runs; students log in
    # again. `prev_token_hash` is the token the last refresh replaced, to spot a reused (stolen) one.
    """
    DO $$
    BEGIN
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns WHERE table_name = 'sessions' AND column_name = 'prev_token_hash'
        ) THEN
            DELETE FROM sessions;
            ALTER TABLE sessions ADD COLUMN prev_token_hash TEXT UNIQUE;
            ALTER TABLE sessions ADD COLUMN rotated_at TIMESTAMPTZ;
        END IF;
    END
    $$
    """,
    # Settings of the student that follow them to every device. Both are off/home until the student changes them.
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS start_page TEXT NOT NULL DEFAULT 'home'",
    "ALTER TABLE users ADD COLUMN IF NOT EXISTS stay_signed_in BOOLEAN NOT NULL DEFAULT FALSE",
    # Students who turned change notifications on. The watcher signs in with the password saved on the user.
    # Everything here is deleted by turning notifications off. Logging out keeps it, so checks keep running.
    """
    CREATE TABLE IF NOT EXISTS notification_settings (
        user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        email TEXT,
        fields TEXT[] NOT NULL,
        status TEXT NOT NULL DEFAULT 'ok',
        last_checked_at TIMESTAMPTZ,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    # Which course tabs are watched as well. Added after the table existed.
    # The absences watch is called attendance now. A database that has the old column keeps the setting under the new
    # name; a new one gets the column under that name. Runs on every start; does nothing once renamed.
    """
    DO $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'notification_settings' AND column_name = 'absences'
        ) AND NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'notification_settings' AND column_name = 'attendance'
        ) THEN
            ALTER TABLE notification_settings RENAME COLUMN absences TO attendance;
        END IF;
    END $$
    """,
    "ALTER TABLE notification_settings ADD COLUMN IF NOT EXISTS attendance BOOLEAN NOT NULL DEFAULT FALSE",
    # Absent and present are watched separately now. `attendance` stays as "either is on" (the watcher's tab watch);
    # students who had it on get both. Safe to repeat: once saved, a student with attendance on has one of the two on.
    "ALTER TABLE notification_settings ADD COLUMN IF NOT EXISTS absent BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE notification_settings ADD COLUMN IF NOT EXISTS present BOOLEAN NOT NULL DEFAULT FALSE",
    "UPDATE notification_settings SET absent = TRUE, present = TRUE WHERE attendance AND NOT absent AND NOT present",
    # The seminars and individual work watch was called individual_work. Rename the column so subscribers keep it.
    """
    DO $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'notification_settings' AND column_name = 'individual_work'
        ) AND NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'notification_settings' AND column_name = 'assessments'
        ) THEN
            ALTER TABLE notification_settings RENAME COLUMN individual_work TO assessments;
        END IF;
    END $$
    """,
    "ALTER TABLE notification_settings ADD COLUMN IF NOT EXISTS assessments BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE notification_settings ADD COLUMN IF NOT EXISTS course_scores BOOLEAN NOT NULL DEFAULT FALSE",
    # Passwords used to be kept per notification setting. Copy them to the user and drop the old column. Runs on every
    # start; does nothing once the column is gone.
    """
    DO $$
    BEGIN
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'notification_settings' AND column_name = 'password_enc'
        ) THEN
            UPDATE users u SET password_enc = n.password_enc FROM notification_settings n WHERE n.user_id = u.id;
            ALTER TABLE notification_settings DROP COLUMN password_enc;
        END IF;
    END $$
    """,
    # Last seen results of each student, used to spot changes.
    """
    CREATE TABLE IF NOT EXISTS grade_snapshots (
        user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        data JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    # Last seen course tab contents of each student, per watch (attendance, work, scores), used to spot changes.
    """
    CREATE TABLE IF NOT EXISTS course_snapshots (
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        watch TEXT NOT NULL,
        data JSONB NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        PRIMARY KEY (user_id, watch)
    )
    """,
    # Absence snapshots used to have their own table. Move them to course_snapshots, then drop it. Runs on every start;
    # does nothing once the table is gone.
    """
    DO $$
    BEGIN
        IF to_regclass('absence_snapshots') IS NOT NULL THEN
            INSERT INTO course_snapshots (user_id, watch, data, updated_at)
                SELECT user_id, 'absences', data, updated_at FROM absence_snapshots ON CONFLICT DO NOTHING;
            DROP TABLE absence_snapshots;
        END IF;
    END $$
    """,
    # The snapshots of the absences watch are kept under its new name, unless the new name already has some. Runs on
    # every start; does nothing once they are renamed.
    """
    UPDATE course_snapshots AS c SET watch = 'attendance'
    WHERE c.watch = 'absences' AND NOT EXISTS (
        SELECT 1 FROM course_snapshots s WHERE s.user_id = c.user_id AND s.watch = 'attendance'
    )
    """,
    # The Telegram chat of a student. A chat belongs to one account at a time.
    """
    CREATE TABLE IF NOT EXISTS telegram_chats (
        user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        chat_id TEXT NOT NULL UNIQUE,
        linked_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    # One-time codes in the link students open from the frontend (t.me/<bot>?start=<code>).
    """
    CREATE TABLE IF NOT EXISTS telegram_link_codes (
        code TEXT PRIMARY KEY,
        user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires_at TIMESTAMPTZ NOT NULL
    )
    """,
    # The profile photo a student uploaded to this service (not to the university site). One per user; it is kept across logouts.
    """
    CREATE TABLE IF NOT EXISTS profile_photos (
        user_id BIGINT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        content_type TEXT NOT NULL,
        data BYTEA NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
)


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    statements: tuple[str, ...]


MIGRATIONS: list[Migration] = [
    Migration(1, "baseline", BASELINE),
]


def migrate(database_url: str, migrations: list[Migration] | None = None) -> list[int]:
    """Apply the steps that are not recorded yet. Returns the versions that were applied now."""
    steps = MIGRATIONS if migrations is None else migrations
    versions = [step.version for step in steps]
    if versions != sorted(set(versions)):
        raise ValueError("Migrations must be numbered in increasing order, without repeats")
    applied_now: list[int] = []
    # One connection, one transaction: the lock is released when it commits or rolls back.
    with psycopg.connect(database_url) as db:
        db.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        db.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        done = {row[0] for row in db.execute("SELECT version FROM schema_migrations")}
        for step in steps:
            if step.version in done:
                continue
            for statement in step.statements:
                db.execute(statement)
            db.execute("INSERT INTO schema_migrations (version, name) VALUES (%s, %s)", (step.version, step.name))
            applied_now.append(step.version)
            log.info("Database migration %s (%s) applied", step.version, step.name)
    return applied_now
