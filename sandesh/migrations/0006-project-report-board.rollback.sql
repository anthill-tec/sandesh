-- Rollback for 0006-project-report-board — removes `report_board` from the
-- project tracker via the SQLite 12-step rebuild (house pattern from
-- 0002/0003/0004), carrying the 7 surviving project columns so all rows (their
-- state, timestamps and cross-project grant) are preserved, and keeping the
-- state CHECK. No FK toggling needed (sandesh never enables PRAGMA
-- foreign_keys).
CREATE TABLE project_old (
    project_id    TEXT PRIMARY KEY,
    state         TEXT NOT NULL DEFAULT 'active'
                  CHECK (state IN ('active','archived','tombstoned')),
    created_at    TEXT NOT NULL DEFAULT (datetime('now')),
    archived_at   TEXT,
    tombstoned_at TEXT,
    xproj_granted_at TEXT,
    xproj_granted_by TEXT
);
INSERT INTO project_old (project_id, state, created_at, archived_at, tombstoned_at,
                         xproj_granted_at, xproj_granted_by)
    SELECT project_id, state, created_at, archived_at, tombstoned_at,
           xproj_granted_at, xproj_granted_by FROM project;
DROP TABLE project;
ALTER TABLE project_old RENAME TO project;
