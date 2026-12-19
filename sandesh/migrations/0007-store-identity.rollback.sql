-- Rollback for 0007-store-identity — removes the store's identity by dropping
-- the single-row `store` table. No other table refers to it, so nothing else
-- changes. Re-applying 0007 writes a new, different `store_id`.

DROP TABLE store;
