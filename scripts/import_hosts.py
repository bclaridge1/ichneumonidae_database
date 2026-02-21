#!/usr/bin/env python3
"""
Import host records from Taxapad export into the database.

Format:
HostFamily-HostSpecies (optional plant)
     Parasitoid1; Parasitoid2; ...
"""

import sqlite3
import re
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "ichneumonidae.db"


def parse_host_line(line):
    """
    Parse a host line like 'Arctiidae-Arctia caja' or 'Arctiidae-Hyphantria cunea (Corylus avellana)'
    Returns: (family, genus, species, plant_host)
    """
    # Check for plant host in parentheses
    plant_match = re.search(r'\(([^)]+)\)$', line)
    plant_host = None
    if plant_match:
        plant_host = plant_match.group(1)
        line = line[:plant_match.start()].strip()

    # Split by dash
    if '-' not in line:
        return None, None, None, None

    parts = line.split('-', 1)
    family = parts[0].strip()
    host_name = parts[1].strip() if len(parts) > 1 else None

    if not host_name:
        return family, None, None, plant_host

    # Parse host name (may be just genus or genus + species)
    name_parts = host_name.split()
    genus = name_parts[0] if name_parts else None
    species = name_parts[1] if len(name_parts) > 1 else None

    return family, genus, species, plant_host


def parse_parasitoid(parasitoid_str):
    """
    Parse a parasitoid string like 'Ichneumon lewisii Cresson,1864'
    Returns: (genus, epithet, author, year)
    """
    parasitoid_str = parasitoid_str.strip()

    # Try: Genus epithet (Author,Year)
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)\s+\(([^,]+),(\d{4})\)', parasitoid_str)
    if match:
        return match.group(1), match.group(2), match.group(3), int(match.group(4))

    # Try: Genus epithet Author,Year
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)\s+([A-Z][^,]*),(\d{4})', parasitoid_str)
    if match:
        return match.group(1), match.group(2), match.group(3), int(match.group(4))

    # Fallback
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)', parasitoid_str)
    if match:
        return match.group(1), match.group(2), None, None

    return None, None, None, None


def get_or_create_host(cursor, family, genus, species, plant_host):
    """Get or create a host taxon and return its ID."""
    cursor.execute("""
        SELECT id FROM host_taxa
        WHERE family = ? AND (genus = ? OR (genus IS NULL AND ? IS NULL))
        AND (species = ? OR (species IS NULL AND ? IS NULL))
        AND (plant_host = ? OR (plant_host IS NULL AND ? IS NULL))
    """, (family, genus, genus, species, species, plant_host, plant_host))
    result = cursor.fetchone()

    if result:
        return result[0]

    cursor.execute("""
        INSERT INTO host_taxa (family, genus, species, plant_host)
        VALUES (?, ?, ?, ?)
    """, (family, genus, species, plant_host))
    return cursor.lastrowid


def import_hosts(filepath, conn):
    """Import host records from Taxapad export file."""
    cursor = conn.cursor()

    # Get Taxapad source ID
    cursor.execute("SELECT id FROM sources WHERE citation_key = 'taxapad_2016'")
    source_id = cursor.fetchone()[0]

    with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
        lines = f.readlines()

    lines = [line.rstrip('\n\r') for line in lines]

    stats = {
        'host_taxa': 0,
        'host_records': 0,
        'parasitoids_not_found': 0
    }

    current_host_id = None
    i = 0

    while i < len(lines):
        line = lines[i]

        # Skip header/empty lines
        if not line.strip() or line.startswith('Statistics/'):
            i += 1
            continue

        # Check if this is a host line (no leading spaces, contains dash)
        if not line.startswith(' ') and '-' in line:
            family, genus, species, plant_host = parse_host_line(line.strip())

            if family:
                current_host_id = get_or_create_host(cursor, family, genus, species, plant_host)
                stats['host_taxa'] += 1

            i += 1
            continue

        # Check if this is a parasitoid line (indented)
        if line.startswith(' ') and current_host_id:
            parasitoid_line = line.strip()
            # Split by semicolon to get individual parasitoids
            parasitoids = [p.strip() for p in parasitoid_line.split(';') if p.strip()]

            for parasitoid_str in parasitoids:
                genus, epithet, author, year = parse_parasitoid(parasitoid_str)

                if not genus or not epithet:
                    continue

                # Find the parasitoid species in the database
                cursor.execute("""
                    SELECT s.id FROM species s
                    JOIN genera g ON s.genus_id = g.id
                    WHERE g.name = ? AND s.epithet = ?
                """, (genus, epithet))
                result = cursor.fetchone()

                if result:
                    species_id = result[0]
                    cursor.execute("""
                        INSERT OR IGNORE INTO host_records
                        (parasitoid_species_id, host_id, source_id)
                        VALUES (?, ?, ?)
                    """, (species_id, current_host_id, source_id))
                    stats['host_records'] += 1
                else:
                    stats['parasitoids_not_found'] += 1

            i += 1
            continue

        i += 1

    conn.commit()
    return stats


def main():
    import sys

    if len(sys.argv) < 2:
        print("Usage: import_hosts.py <hosts_file.txt>")
        sys.exit(1)

    filepath = Path(sys.argv[1])
    if not filepath.exists():
        print(f"File not found: {filepath}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)

    print(f"Importing host records from: {filepath}")
    stats = import_hosts(filepath, conn)

    print("\nImport complete!")
    for key, value in stats.items():
        print(f"  {key}: {value}")

    conn.close()


if __name__ == '__main__':
    main()
