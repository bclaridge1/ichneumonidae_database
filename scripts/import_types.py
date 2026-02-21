#!/usr/bin/env python3
"""
Import type species designations from Taxapad export into the database.

Format:
Ichneumonidae-GenusName
     TypeSpeciesName Author,Year
"""

import sqlite3
import re
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "ichneumonidae.db"


def parse_type_species(species_str):
    """
    Parse a type species string like 'Abzaria latipetiolaris Cameron,1885'
    Returns: (genus, epithet, author, year)
    """
    species_str = species_str.strip()

    # Try: Genus epithet (Author,Year)
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)\s+\(([^,]+),(\d{4})\)', species_str)
    if match:
        return match.group(1), match.group(2), match.group(3), int(match.group(4))

    # Try: Genus epithet Author,Year
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)\s+([A-Z][^,]*),(\d{4})', species_str)
    if match:
        return match.group(1), match.group(2), match.group(3), int(match.group(4))

    # Fallback
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)', species_str)
    if match:
        return match.group(1), match.group(2), None, None

    return None, None, None, None


def import_types(filepath, conn):
    """Import type species designations from Taxapad export file."""
    cursor = conn.cursor()

    # Get Taxapad source ID
    cursor.execute("SELECT id FROM sources WHERE citation_key = 'taxapad_2016'")
    source_id = cursor.fetchone()[0]

    with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
        lines = f.readlines()

    lines = [line.rstrip('\n\r') for line in lines]

    stats = {
        'type_designations': 0,
        'genera_not_found': 0,
        'species_not_found': 0
    }

    current_genus_name = None
    i = 0

    while i < len(lines):
        line = lines[i]

        # Skip header/empty lines
        if not line.strip() or line.startswith('Statistics/'):
            i += 1
            continue

        # Check if this is a genus line (Ichneumonidae-GenusName)
        if line.startswith('Ichneumonidae-') and not line.startswith(' '):
            genus_part = line.replace('Ichneumonidae-', '').strip()
            current_genus_name = genus_part
            i += 1
            continue

        # Check if this is a type species line (indented)
        if line.startswith(' ') and current_genus_name:
            type_species_str = line.strip()
            genus, epithet, author, year = parse_type_species(type_species_str)

            if genus and epithet:
                # Find the genus in the database
                cursor.execute("""
                    SELECT id FROM genera WHERE name = ?
                """, (current_genus_name,))
                genus_result = cursor.fetchone()

                if genus_result:
                    genus_id = genus_result[0]

                    # Find the type species
                    cursor.execute("""
                        SELECT s.id FROM species s
                        JOIN genera g ON s.genus_id = g.id
                        WHERE g.name = ? AND s.epithet = ?
                    """, (genus, epithet))
                    species_result = cursor.fetchone()

                    if species_result:
                        species_id = species_result[0]

                        # Insert type designation
                        cursor.execute("""
                            INSERT OR REPLACE INTO type_designations
                            (genus_id, type_species_id, source_id)
                            VALUES (?, ?, ?)
                        """, (genus_id, species_id, source_id))
                        stats['type_designations'] += 1
                    else:
                        stats['species_not_found'] += 1
                else:
                    stats['genera_not_found'] += 1

            i += 1
            continue

        i += 1

    conn.commit()
    return stats


def main():
    import sys

    if len(sys.argv) < 2:
        print("Usage: import_types.py <typeof_file.txt>")
        sys.exit(1)

    filepath = Path(sys.argv[1])
    if not filepath.exists():
        print(f"File not found: {filepath}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)

    print(f"Importing type designations from: {filepath}")
    stats = import_types(filepath, conn)

    print("\nImport complete!")
    for key, value in stats.items():
        print(f"  {key}: {value}")

    conn.close()


if __name__ == '__main__':
    main()
