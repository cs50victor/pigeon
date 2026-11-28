#!/usr/bin/env python3
"""Prove compile-time SQL validation fails when the migrated schema is incompatible."""
import os
import pathlib
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "tests"))
from support import ROOT, database, sql

with database() as url:
    env = dict(os.environ, DATABASE_URL=url, SQLX_OFFLINE="false")
    subprocess.run(["cargo", "sqlx", "migrate", "run"], cwd=ROOT, env=env, check=True)
    subprocess.run(["cargo", "check", "--locked"], cwd=ROOT, env=env, check=True)
    # Keep the SQL source unchanged: only the database column's type is incompatible.
    # Remove body CHECK constraints so the mutation reaches the compiler guard,
    # rather than PostgreSQL rejecting the changed type during ALTER TABLE.
    sql(url, """DO $$ DECLARE constraint_name text; BEGIN
      FOR constraint_name IN
        SELECT c.conname FROM pg_constraint c JOIN pg_attribute a
          ON a.attrelid=c.conrelid AND a.attnum=ANY(c.conkey)
        WHERE c.contype='c' AND c.conrelid='posts'::regclass AND a.attname='body'
      LOOP EXECUTE format('ALTER TABLE posts DROP CONSTRAINT %I', constraint_name);
      END LOOP;
    END $$;
    ALTER TABLE posts ALTER COLUMN body TYPE integer USING 0""")
    subprocess.run(["cargo", "clean", "-p", "pigeon"], cwd=ROOT, env=env, check=True)
    result = subprocess.run(["cargo", "check", "--locked"], cwd=ROOT, env=env, text=True, capture_output=True)
    mapping_error = "String" in result.stderr and "i32" in result.stderr and any(
        marker in result.stderr for marker in ["mismatched types", "trait bound"])
    if result.returncode == 0 or not mapping_error:
        print(result.stdout, result.stderr)
        raise SystemExit("Expected compile-time SQL/result-mapping failure was not detected")
    print("Incompatible SQL column type was rejected by cargo check")
