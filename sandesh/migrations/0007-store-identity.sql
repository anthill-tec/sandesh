-- 0007-store-identity — the store's lasting identity.
--
-- Adds the single-row `store` table (CR-SAN-057 §S1): `store_id` is a random
-- version-4 UUID, written once when the store first reaches this step and never
-- changed after, so a store's message records reported to a Crucible board can
-- be told apart from another store's. `CHECK (id = 1)` keeps it to one row.
-- The UUID is built in SQL — lowercase canonical 8-4-4-4-12, version nibble 4,
-- variant character from `89ab` — so the step runs the same under yoyo and the
-- stdlib placement replay.
--
-- MECHANISM NOTE: since CR-SAN-061 a new store is recorded at creation (every
-- packaged migration marked, none run) and an unrecorded store is placed by its
-- shape, so this step only ever runs on a store at 0006's shape. sandesh_db._SCHEMA
-- declares the same table, and its creation path inserts the row in the same
-- transaction, so a fresh store holds the same single row as a migrated one.
--
-- Rollback (sibling 0007-store-identity.rollback.sql) drops the table.

CREATE TABLE store (id INTEGER PRIMARY KEY CHECK (id = 1), store_id TEXT NOT NULL);

INSERT INTO store (id, store_id) VALUES (1, (
    SELECT substr(h, 1, 8) || '-' || substr(h, 9, 4) || '-4' || substr(h, 14, 3) || '-'
           || substr('89ab', 1 + (abs(random()) % 4), 1) || substr(h, 18, 3) || '-'
           || substr(h, 21, 12)
    FROM (SELECT lower(hex(randomblob(16))) AS h)
));
