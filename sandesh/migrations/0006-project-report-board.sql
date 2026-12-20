-- 0006-project-report-board — the project's report board.
--
-- Adds `report_board` (TEXT, nullable, no default; NULL = no board set) to the
-- `project` tracker row (CR-SAN-056 §S1): the Crucible board URL a project's
-- message records are reported to (CR-SAN-057). Every existing project
-- migrates to NULL.
--
-- MECHANISM NOTE: since CR-SAN-061 a new store is recorded at creation (every
-- packaged migration marked, none run) and an unrecorded store is placed by its
-- shape, so this step only ever runs on a store at 0005's shape — a plain
-- `ALTER TABLE ADD COLUMN` is safe. sandesh_db._SCHEMA appends the same column
-- last, so a fresh store's column order equals a migrated store's.
--
-- Rollback (sibling 0006-project-report-board.rollback.sql) rebuilds project
-- without the column via the house 12-step rebuild, preserving every row.

ALTER TABLE project ADD COLUMN report_board TEXT;
