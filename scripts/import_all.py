#!/usr/bin/env python3
"""
Master import script - imports all Taxapad data into the database.
"""

import sqlite3
from pathlib import Path

# Import the individual import functions
from init_db import init_database, DB_PATH
from import_nomenclature import import_nomenclature
from import_distribution import import_distribution
from import_hosts import import_hosts
from import_types import import_types

# Default data paths
DATA_DIR = Path(__file__).parent.parent / "data_taxapad"


def main():
    print("=" * 60)
    print("Ichneumonidae Database - Full Import")
    print("=" * 60)

    # Step 1: Initialize database
    print("\n[1/5] Initializing database...")
    init_database()

    conn = sqlite3.connect(DB_PATH)

    # Step 2: Import nomenclature
    nomenclature_file = DATA_DIR / "ichneumonidae_nomenclature.txt"
    if nomenclature_file.exists():
        print(f"\n[2/5] Importing nomenclature from {nomenclature_file.name}...")
        stats = import_nomenclature(nomenclature_file, conn)
        for key, value in stats.items():
            print(f"       {key}: {value}")
    else:
        print(f"\n[2/5] Skipping nomenclature - file not found: {nomenclature_file}")

    # Step 3: Import distribution
    distribution_file = DATA_DIR / "Ichneumonidae_distribution.txt"
    if distribution_file.exists():
        print(f"\n[3/5] Importing distribution from {distribution_file.name}...")
        stats = import_distribution(distribution_file, conn)
        for key, value in stats.items():
            print(f"       {key}: {value}")
    else:
        print(f"\n[3/5] Skipping distribution - file not found: {distribution_file}")

    # Step 4: Import hosts
    hosts_file = DATA_DIR / "ichneumonidae_hosts.txt"
    if hosts_file.exists():
        print(f"\n[4/5] Importing host records from {hosts_file.name}...")
        stats = import_hosts(hosts_file, conn)
        for key, value in stats.items():
            print(f"       {key}: {value}")
    else:
        print(f"\n[4/5] Skipping hosts - file not found: {hosts_file}")

    # Step 5: Import type designations
    types_file = DATA_DIR / "Ichneumoninae_typeof.txt"
    if types_file.exists():
        print(f"\n[5/5] Importing type designations from {types_file.name}...")
        stats = import_types(types_file, conn)
        for key, value in stats.items():
            print(f"       {key}: {value}")
    else:
        print(f"\n[5/5] Skipping types - file not found: {types_file}")

    # Summary
    print("\n" + "=" * 60)
    print("Import Complete! Database summary:")
    print("=" * 60)

    cursor = conn.cursor()
    tables = [
        'tribes', 'genera', 'species', 'subspecies',
        'genus_synonyms', 'species_synonyms',
        'regions', 'distributions',
        'host_taxa', 'host_records',
        'type_designations'
    ]

    for table in tables:
        cursor.execute(f"SELECT COUNT(*) FROM {table}")
        count = cursor.fetchone()[0]
        print(f"  {table}: {count}")

    conn.close()
    print(f"\nDatabase saved to: {DB_PATH}")


if __name__ == '__main__':
    main()
