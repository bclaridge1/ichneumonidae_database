#!/usr/bin/env python3
"""
Migration: Add subfamily_id to genera table and create taxonomic_changes table.

Run this once against an existing ichneumonidae.db to bring it up to the new schema.
Always back up your database first.
"""

import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "ichneumonidae.db"


def migrate(db_path=DB_PATH):
    if not db_path.exists():
        print(f"Database not found: {db_path}")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA foreign_keys = ON")
    cur = conn.cursor()

    # --- Step 1: Add subfamily_id column to genera ---
    cur.execute("PRAGMA table_info(genera)")
    columns = [row[1] for row in cur.fetchall()]
    if "subfamily_id" in columns:
        print("Column genera.subfamily_id already exists, skipping ALTER TABLE.")
    else:
        print("Adding subfamily_id column to genera...")
        cur.execute("ALTER TABLE genera ADD COLUMN subfamily_id INTEGER REFERENCES subfamilies(id)")

    # --- Step 2: Backfill subfamily_id from tribes ---
    print("Backfilling subfamily_id from tribes...")
    cur.execute("""
        UPDATE genera
        SET subfamily_id = (SELECT subfamily_id FROM tribes WHERE tribes.id = genera.tribe_id)
        WHERE tribe_id IS NOT NULL AND subfamily_id IS NULL
    """)
    backfilled = cur.rowcount
    print(f"  Backfilled {backfilled} genera from their tribe's subfamily.")

    # Check for genera with no subfamily_id (tribeless genera)
    cur.execute("SELECT id, name FROM genera WHERE subfamily_id IS NULL")
    orphans = cur.fetchall()
    if orphans:
        print(f"\n  WARNING: {len(orphans)} genera have no subfamily_id (no tribe association):")
        for gid, gname in orphans:
            print(f"    - {gname} (id={gid})")
        print("  These will need to be assigned a subfamily manually.\n")
    else:
        print("  All genera have subfamily_id set.")

    # --- Step 3: Create taxonomic_changes table ---
    print("Creating taxonomic_changes table...")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS taxonomic_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source_id INTEGER NOT NULL REFERENCES sources(id),
            change_type TEXT NOT NULL,
            taxon_type TEXT NOT NULL,
            taxon_name TEXT NOT NULL,
            details TEXT NOT NULL,
            notes TEXT,
            applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)

    # --- Step 4: Drop and recreate views ---
    print("Updating views...")
    cur.execute("DROP VIEW IF EXISTS v_full_species")
    cur.execute("""
        CREATE VIEW IF NOT EXISTS v_full_species AS
        SELECT
            s.id,
            g.name as genus,
            g.subgenus,
            s.epithet,
            s.author,
            s.year,
            s.original_genus,
            s.status,
            t.name as tribe,
            sf.name as subfamily
        FROM species s
        JOIN genera g ON s.genus_id = g.id
        LEFT JOIN tribes t ON g.tribe_id = t.id
        JOIN subfamilies sf ON g.subfamily_id = sf.id
    """)

    # v_species_with_synonyms is unchanged but recreate for safety
    cur.execute("DROP VIEW IF EXISTS v_species_with_synonyms")
    cur.execute("""
        CREATE VIEW IF NOT EXISTS v_species_with_synonyms AS
        SELECT
            s.id,
            g.name || ' ' || s.epithet as valid_name,
            s.author,
            GROUP_CONCAT(ss.synonym_epithet || ' ' || COALESCE(ss.author, ''), '; ') as synonyms
        FROM species s
        JOIN genera g ON s.genus_id = g.id
        LEFT JOIN species_synonyms ss ON s.id = ss.valid_species_id
        GROUP BY s.id
    """)

    # --- Step 5: Add new indexes ---
    print("Adding indexes...")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_genera_subfamily ON genera(subfamily_id)")
    cur.execute("CREATE INDEX IF NOT EXISTS idx_taxonomic_changes_type ON taxonomic_changes(change_type)")

    conn.commit()

    # --- Report ---
    cur.execute("SELECT COUNT(*) FROM genera")
    total = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM genera WHERE subfamily_id IS NOT NULL")
    with_sf = cur.fetchone()[0]
    print(f"\nMigration complete: {with_sf}/{total} genera have subfamily_id set.")

    conn.close()


if __name__ == "__main__":
    migrate()
