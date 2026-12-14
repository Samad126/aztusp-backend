"""Numbered migrations, each on a database of its own. Need a Postgres: set TEST_DATABASE_URL, otherwise they are skipped."""

import os
import secrets
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from cryptography.fernet import Fernet
from psycopg.conninfo import make_conninfo

from app.db import migrations
from app.db import UserStore
from app.db.migrations import BASELINE, Migration, migrate

DATABASE_URL = os.getenv("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DATABASE_URL, reason="TEST_DATABASE_URL not set")

TABLES = {"users", "sessions", "notification_settings", "telegram_chats", "telegram_link_codes", "profile_photos", "grade_snapshots", "course_snapshots"}


@pytest.fixture
def database():
    """The address of an empty database that is dropped afterwards."""
    name = f"migr_{secrets.token_hex(4)}"
    with psycopg.connect(DATABASE_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    yield make_conninfo(DATABASE_URL, dbname=name)
    with psycopg.connect(DATABASE_URL, autocommit=True) as admin:
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def tables(url) -> set[str]:
    with psycopg.connect(url) as db:
        return {row[0] for row in db.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}


def versions(url) -> list[int]:
    with psycopg.connect(url) as db:
        return [row[0] for row in db.execute("SELECT version FROM schema_migrations ORDER BY version")]


def test_an_empty_database_gets_every_table_and_step_1_is_recorded(database):
    assert migrate(database) == [1]

    assert TABLES <= tables(database)
    assert versions(database) == [1]


def test_a_second_start_runs_nothing(database):
    migrate(database)
    with psycopg.connect(database) as db:
        db.execute("DROP TABLE profile_photos")  # would come back if step 1 ran again

    assert migrate(database) == []
    assert "profile_photos" not in tables(database)


def test_a_database_from_before_the_migrations_keeps_its_data_and_is_stamped(database):
    # What every earlier version left: the tables and rows, but no schema_migrations table.
    with psycopg.connect(database) as db:
        for statement in BASELINE:
            db.execute(statement)
        db.execute("INSERT INTO users (site_username, cookies_enc) VALUES ('M1', NULL)")

    assert migrate(database) == [1]

    with psycopg.connect(database) as db:
        assert db.execute("SELECT site_username FROM users").fetchall() == [("M1",)]
    assert versions(database) == [1]


def test_a_new_step_runs_once_after_the_ones_before_it(database):
    migrate(database)
    extra = [*migrations.MIGRATIONS, Migration(2, "add notes", ("CREATE TABLE notes (id int)",))]

    assert migrate(database, extra) == [2]
    assert migrate(database, extra) == []
    assert versions(database) == [1, 2] and "notes" in tables(database)


def test_a_failing_step_rolls_back_and_is_not_recorded(database):
    migrate(database)
    broken = [*migrations.MIGRATIONS, Migration(2, "broken", ("CREATE TABLE half (id int)", "SELECT * FROM missing_table"))]

    with pytest.raises(psycopg.errors.UndefinedTable):
        migrate(database, broken)

    assert versions(database) == [1] and "half" not in tables(database)
    # Fixed in a later start: the step is tried again.
    fixed = [*migrations.MIGRATIONS, Migration(2, "fixed", ("CREATE TABLE half (id int)",))]
    assert migrate(database, fixed) == [2]


def test_steps_must_be_numbered_in_order(database):
    with pytest.raises(ValueError):
        migrate(database, [Migration(2, "b", ()), Migration(1, "a", ())])
    with pytest.raises(ValueError):
        migrate(database, [Migration(1, "a", ()), Migration(1, "again", ())])


def test_two_processes_starting_together_on_a_new_database_do_not_collide(database):
    key = Fernet.generate_key().decode()

    def start(_):
        store = UserStore(database, key)  # the API and the watcher both do this at start-up
        store.close()

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(start, range(4)))  # raises if any start failed

    assert versions(database) == [1] and TABLES <= tables(database)
