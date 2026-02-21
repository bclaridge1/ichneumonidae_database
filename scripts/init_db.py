#!/usr/bin/env python3
"""
Initialize the Ichneumonidae database with the schema.
"""

import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "ichneumonidae.db"
SCHEMA_PATH = Path(__file__).parent / "schema.sql"


def init_database():
    """Create the database and apply the schema."""
    # Ensure data directory exists
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)

    # Connect and create tables (drop existing tables first for clean rebuild)
    conn = sqlite3.connect(DB_PATH)

    # Drop all existing tables
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'sqlite_sequence'")
    for (table_name,) in cursor.fetchall():
        cursor.execute(f"DROP TABLE IF EXISTS [{table_name}]")
    conn.commit()

    with open(SCHEMA_PATH, 'r') as f:
        schema_sql = f.read()

    conn.executescript(schema_sql)
    conn.commit()

    # Verify
    cursor = conn.cursor()
    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
    tables = cursor.fetchall()

    print(f"Database created at: {DB_PATH}")
    print(f"Tables created: {len(tables)}")
    for table in tables:
        cursor.execute(f"SELECT COUNT(*) FROM {table[0]}")
        count = cursor.fetchone()[0]
        print(f"  - {table[0]}: {count} rows")

    conn.close()
    return DB_PATH


if __name__ == '__main__':
    init_database()
