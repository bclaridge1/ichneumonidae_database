#!/usr/bin/env python3
"""
Import distribution data from the JSON file into the database.
"""

import sqlite3
import json
import re
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "ichneumonidae.db"


def get_or_create_region(cursor, region_name, source_id):
    """Get or create a region and return its ID."""
    cursor.execute("SELECT id FROM regions WHERE name = ?", (region_name,))
    result = cursor.fetchone()
    if result:
        return result[0]

    cursor.execute("""
        INSERT INTO regions (name, region_type) VALUES (?, ?)
    """, (region_name, 'unknown'))
    return cursor.lastrowid


def parse_species_string(species_str):
    """
    Parse a species string like 'Genus epithet Author,Year' or 'Genus epithet (Author,Year)'
    Returns: (genus, epithet, author, year)
    """
    # Try: Genus epithet (Author,Year)
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)\s+\(([^,]+),(\d{4})\)', species_str)
    if match:
        return match.group(1), match.group(2), match.group(3), int(match.group(4))

    # Try: Genus epithet Author,Year
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)\s+([A-Z][^,]*),(\d{4})', species_str)
    if match:
        return match.group(1), match.group(2), match.group(3), int(match.group(4))

    # Fallback: just get genus and epithet
    match = re.match(r'^([A-Z][a-z]+)\s+([a-z]+)', species_str)
    if match:
        return match.group(1), match.group(2), None, None

    return None, None, None, None


def detect_file_format(filepath):
    """Detect whether the file is JSON or Taxapad text format."""
    # Try reading with multiple encodings
    for encoding in ['utf-8', 'latin-1']:
        try:
            with open(filepath, 'r', encoding=encoding) as f:
                first_line = f.readline().strip()
            if first_line.startswith('{') or first_line.startswith('['):
                return 'json', encoding
            return 'taxapad', encoding
        except UnicodeDecodeError:
            continue
    return 'taxapad', 'latin-1'


def import_distribution_taxapad(filepath, conn, encoding='latin-1'):
    """Import distribution data from a Taxapad text export.

    Format:
        Statistics/Subfamily/country
        RegionName
             Species1 Author,Year; Species2 (Author,Year); ...
        RegionName
             ...
    """
    cursor = conn.cursor()

    cursor.execute("SELECT id FROM sources WHERE citation_key = 'taxapad_2016'")
    source_id = cursor.fetchone()[0]

    with open(filepath, 'r', encoding=encoding, errors='replace') as f:
        lines = f.readlines()

    lines = [line.rstrip('\n\r') for line in lines]

    stats = {
        'regions': 0,
        'distributions': 0,
        'species_not_found': 0,
        'species_not_found_names': []
    }

    current_region = None
    current_region_id = None

    for line in lines:
        stripped = line.strip()

        # Skip header line (e.g., "Statistics/Banchinae/country")
        if not stripped or '/' in stripped:
            continue

        indent = len(line) - len(line.lstrip(' \t'))

        if indent == 0:
            # Region name (no indent)
            current_region = stripped
            current_region_id = get_or_create_region(cursor, current_region, source_id)
            stats['regions'] += 1
        elif current_region_id is not None:
            # Indented species list, semicolon-separated
            species_entries = [s.strip() for s in stripped.split(';') if s.strip()]
            for species_str in species_entries:
                genus, epithet, author, year = parse_species_string(species_str)

                if not genus or not epithet:
                    continue

                cursor.execute("""
                    SELECT s.id FROM species s
                    JOIN genera g ON s.genus_id = g.id
                    WHERE g.name = ? AND s.epithet = ?
                """, (genus, epithet))
                result = cursor.fetchone()

                if result:
                    cursor.execute("""
                        INSERT OR IGNORE INTO distributions
                        (species_id, region_id, source_id)
                        VALUES (?, ?, ?)
                    """, (result[0], current_region_id, source_id))
                    stats['distributions'] += 1
                else:
                    stats['species_not_found'] += 1
                    name = f"{genus} {epithet}"
                    if name not in stats['species_not_found_names']:
                        stats['species_not_found_names'].append(name)

    conn.commit()
    return stats


def import_distribution_json(filepath, conn, encoding='utf-8'):
    """Import distribution data from JSON file."""
    cursor = conn.cursor()

    cursor.execute("SELECT id FROM sources WHERE citation_key = 'taxapad_2016'")
    source_id = cursor.fetchone()[0]

    with open(filepath, 'r', encoding=encoding) as f:
        data = json.load(f)

    stats = {
        'regions': 0,
        'distributions': 0,
        'species_not_found': 0
    }

    for genus_name, genus_data in data.items():
        if not isinstance(genus_data, dict) or 'stateDiversity' not in genus_data:
            continue

        for region_entry in genus_data['stateDiversity']:
            region_name = region_entry.get('name')
            species_list = region_entry.get('species', [])

            if not region_name:
                continue

            region_id = get_or_create_region(cursor, region_name, source_id)
            stats['regions'] += 1

            for species_str in species_list:
                genus, epithet, author, year = parse_species_string(species_str)

                if not genus or not epithet:
                    continue

                cursor.execute("""
                    SELECT s.id FROM species s
                    JOIN genera g ON s.genus_id = g.id
                    WHERE g.name = ? AND s.epithet = ?
                """, (genus, epithet))
                result = cursor.fetchone()

                if result:
                    species_id = result[0]
                    cursor.execute("""
                        INSERT OR IGNORE INTO distributions
                        (species_id, region_id, source_id)
                        VALUES (?, ?, ?)
                    """, (species_id, region_id, source_id))
                    stats['distributions'] += 1
                else:
                    stats['species_not_found'] += 1

    conn.commit()
    return stats


def import_distribution(filepath, conn):
    """Import distribution data, auto-detecting file format."""
    fmt, encoding = detect_file_format(filepath)
    if fmt == 'json':
        return import_distribution_json(filepath, conn, encoding)
    else:
        return import_distribution_taxapad(filepath, conn, encoding)


def main():
    import sys

    if len(sys.argv) < 2:
        print("Usage: import_distribution.py <distribution.json>")
        sys.exit(1)

    filepath = Path(sys.argv[1])
    if not filepath.exists():
        print(f"File not found: {filepath}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)

    print(f"Importing distribution from: {filepath}")
    stats = import_distribution(filepath, conn)

    print("\nImport complete!")
    for key, value in stats.items():
        if key == 'species_not_found_names':
            if value:
                print(f"\n  Species not found in database ({len(value)}):")
                for name in value[:20]:
                    print(f"    - {name}")
                if len(value) > 20:
                    print(f"    ... and {len(value) - 20} more")
        else:
            print(f"  {key}: {value}")

    conn.close()


if __name__ == '__main__':
    main()
