-- Test-only migration, copied into a disposable image. Never ship this fixture.
CREATE TABLE pigeon_upgrade_transaction_probe (id boolean PRIMARY KEY CHECK (id));
ALTER TABLE channels ADD COLUMN pigeon_upgrade_probe text NOT NULL DEFAULT 'migrated';
-- Keep the lock held long enough for the second startup migrator to overlap.
SELECT pg_sleep(1);
