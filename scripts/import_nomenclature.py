#!/usr/bin/env python3
"""
Import Taxapad nomenclature data into the database.
"""

import sqlite3
import re
import json
from pathlib import Path

DB_PATH = Path(__file__).parent.parent / "data" / "ichneumonidae.db"


def get_indentation(line):
    """Return the number of leading spaces in a line."""
    return len(line) - len(line.lstrip(' '))


def parse_annotations(text):
    """Extract annotations like [homonym], [infra-subspecies] from text."""
    annotations = re.findall(r'\[([^\]]+)\]', text)
    clean_text = re.sub(r'\s*\[[^\]]+\]', '', text).strip()
    return clean_text, annotations


def parse_author_year(author_str):
    """Parse 'Author,Year' into (author, year)."""
    if not author_str:
        return None, None
    match = re.match(r'^(.+?),(\d{4})$', author_str.strip())
    if match:
        return match.group(1).strip(), int(match.group(2))
    return author_str.strip(), None


def parse_author_citation(text):
    """
    Parse author citation from a name string.
    Returns: (name, author, year, original_genus)
    """
    text = text.strip()

    # Check for original combination: name (Author,Year) (OriginalGenus)
    match = re.match(r'^(.+?)\s+\(([^,]+),(\d{4})\)\s+\(([^)]+)\)$', text)
    if match:
        name = match.group(1).strip()
        author = match.group(2).strip()
        year = int(match.group(3))
        original_genus = match.group(4).strip()
        return name, author, year, original_genus

    # Check for simple: name Author,Year
    match = re.match(r'^(.+?)\s+([A-Z][^,]*),(\d{4})$', text)
    if match:
        name = match.group(1).strip()
        author = match.group(2).strip()
        year = int(match.group(3))
        return name, author, year, None

    return text, None, None, None


def parse_genus_line(text):
    """Parse a genus line which may include subgenus."""
    text = text.strip()

    # Check for subgenus: Genus (Subgenus) Author,Year
    match = re.match(r'^([A-Z][a-z]+)\s+\(([A-Z][a-z]+)\)\s+([A-Z][^,]*),(\d{4})$', text)
    if match:
        return match.group(1), match.group(2), match.group(3).strip(), int(match.group(4))

    # Simple genus: Genus Author,Year
    match = re.match(r'^([A-Z][a-z]+)\s+([A-Z][^,]*),(\d{4})$', text)
    if match:
        return match.group(1), None, match.group(2).strip(), int(match.group(3))

    return text, None, None, None


def is_tribe_or_subfamily(line):
    """Check if line is a tribe or subfamily (ALL CAPS name)."""
    stripped = line.strip()
    if not stripped:
        return False
    # Use permissive regex to handle international characters in author names (e.g., Förster)
    match = re.match(r'^[A-Z]{2,}[A-Z\s]*\s+[^,]+,\d{4}$', stripped)
    return match is not None


def import_nomenclature(filepath, conn):
    """Import nomenclature from a Taxapad export file."""
    cursor = conn.cursor()

    # Get Taxapad source ID
    cursor.execute("SELECT id FROM sources WHERE citation_key = 'taxapad_2016'")
    source_id = cursor.fetchone()[0]

    with open(filepath, 'r', encoding='utf-8', errors='replace') as f:
        lines = f.readlines()

    lines = [line.rstrip('\n\r') for line in lines]

    current_subfamily_id = None
    current_tribe_id = None
    current_genus_id = None
    current_species_id = None
    current_subspecies_id = None

    stats = {
        'subfamilies': 0,
        'tribes': 0,
        'genera': 0,
        'species': 0,
        'subspecies': 0,
        'genus_synonyms': 0,
        'species_synonyms': 0,
        'subspecies_synonyms': 0
    }

    # Try to detect subfamily from filename (e.g., Ichneumoninae_nomenclature.txt)
    filename = filepath.name if hasattr(filepath, 'name') else str(filepath)
    filename_match = re.match(r'^([A-Za-z]+inae)', filename.split('/')[-1])
    if filename_match:
        subfamily_name = filename_match.group(1).upper()
        cursor.execute("""
            INSERT OR IGNORE INTO subfamilies (name, source_id)
            VALUES (?, ?)
        """, (subfamily_name, source_id))
        cursor.execute("SELECT id FROM subfamilies WHERE name = ?", (subfamily_name,))
        result = cursor.fetchone()
        if result:
            current_subfamily_id = result[0]
            stats['subfamilies'] += 1

    for line in lines:
        if not line.strip():
            continue

        indent = get_indentation(line)
        stripped = line.strip()
        clean_text, annotations = parse_annotations(stripped)
        annotations_json = json.dumps(annotations) if annotations else None

        # SUBFAMILY or TRIBE (ALL CAPS at indent 0)
        if indent == 0 and is_tribe_or_subfamily(line):
            match = re.match(r'^([A-Z]+)\s+([^,]+),(\d{4})$', clean_text)
            if match:
                taxon_name = match.group(1)
                author = match.group(2)
                year = int(match.group(3))

                # SUBFAMILY (ends with INAE)
                if taxon_name.endswith('INAE'):
                    cursor.execute("""
                        INSERT OR IGNORE INTO subfamilies (name, author, year, source_id)
                        VALUES (?, ?, ?, ?)
                    """, (taxon_name, author, year, source_id))
                    cursor.execute("SELECT id FROM subfamilies WHERE name = ?", (taxon_name,))
                    current_subfamily_id = cursor.fetchone()[0]
                    current_tribe_id = None
                    stats['subfamilies'] += 1

                # TRIBE (ends with INI)
                elif taxon_name.endswith('INI'):
                    cursor.execute("""
                        INSERT OR IGNORE INTO tribes (subfamily_id, name, author, year, source_id)
                        VALUES (?, ?, ?, ?, ?)
                    """, (current_subfamily_id, taxon_name, author, year, source_id))
                    cursor.execute("SELECT id FROM tribes WHERE name = ?", (taxon_name,))
                    current_tribe_id = cursor.fetchone()[0]
                    stats['tribes'] += 1
            continue

        # GENUS (no indent, capitalized, not all caps)
        if indent == 0 and clean_text and clean_text[0].isupper() and not clean_text.split()[0].isupper():
            genus_name, subgenus, author, year = parse_genus_line(clean_text)

            cursor.execute("""
                INSERT OR IGNORE INTO genera (tribe_id, subfamily_id, name, subgenus, author, year, annotations, source_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (current_tribe_id, current_subfamily_id, genus_name, subgenus, author, year, annotations_json, source_id))

            cursor.execute("""
                SELECT id FROM genera WHERE name = ? AND (subgenus = ? OR (subgenus IS NULL AND ? IS NULL))
            """, (genus_name, subgenus, subgenus))
            result = cursor.fetchone()
            if result:
                current_genus_id = result[0]
                stats['genera'] += 1
            current_species_id = None
            current_subspecies_id = None
            continue

        # GENUS SYNONYM (4 spaces, capitalized)
        if indent == 4 and clean_text and clean_text[0].isupper() and current_genus_id:
            name, author, year, _ = parse_author_citation(clean_text)

            cursor.execute("""
                INSERT OR IGNORE INTO genus_synonyms
                (valid_genus_id, synonym_name, author, year, annotations, source_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (current_genus_id, name, author, year, annotations_json, source_id))
            stats['genus_synonyms'] += 1
            continue

        # SPECIES (2 spaces, lowercase)
        if indent == 2 and clean_text and clean_text[0].islower() and current_genus_id:
            name, author, year, original_genus = parse_author_citation(clean_text)
            epithet = name.split()[-1] if name else None

            if epithet:
                cursor.execute("""
                    INSERT OR IGNORE INTO species
                    (genus_id, epithet, author, year, original_genus, source_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (current_genus_id, epithet, author, year, original_genus, source_id))

                cursor.execute("""
                    SELECT id FROM species WHERE genus_id = ? AND epithet = ?
                """, (current_genus_id, epithet))
                result = cursor.fetchone()
                if result:
                    current_species_id = result[0]
                    stats['species'] += 1
                current_subspecies_id = None
            continue

        # SUBSPECIES (4 spaces, lowercase)
        if indent == 4 and clean_text and clean_text[0].islower() and current_species_id:
            name, author, year, original_genus = parse_author_citation(clean_text)
            parts = name.split()
            ssp_epithet = parts[-1] if parts else None

            if ssp_epithet:
                cursor.execute("""
                    INSERT OR IGNORE INTO subspecies
                    (species_id, epithet, author, year, original_genus, source_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (current_species_id, ssp_epithet, author, year, original_genus, source_id))

                cursor.execute("""
                    SELECT id FROM subspecies WHERE species_id = ? AND epithet = ?
                """, (current_species_id, ssp_epithet))
                result = cursor.fetchone()
                if result:
                    current_subspecies_id = result[0]
                    stats['subspecies'] += 1
            continue

        # SPECIES SYNONYM (6 spaces, lowercase)
        if indent == 6 and clean_text and clean_text[0].islower() and current_species_id:
            name, author, year, original_genus = parse_author_citation(clean_text)
            epithet = name.split()[-1] if name else None

            if epithet:
                cursor.execute("""
                    INSERT OR IGNORE INTO species_synonyms
                    (valid_species_id, synonym_epithet, author, year, original_genus, annotations, source_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (current_species_id, epithet, author, year, original_genus, annotations_json, source_id))
                stats['species_synonyms'] += 1
            continue

        # SUBSPECIES SYNONYM (8 spaces, lowercase)
        if indent == 8 and clean_text and clean_text[0].islower() and current_subspecies_id:
            name, author, year, original_genus = parse_author_citation(clean_text)
            epithet = name.split()[-1] if name else None

            if epithet:
                cursor.execute("""
                    INSERT OR IGNORE INTO subspecies_synonyms
                    (valid_subspecies_id, synonym_epithet, author, year, original_genus, annotations, source_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (current_subspecies_id, epithet, author, year, original_genus, annotations_json, source_id))
                stats['subspecies_synonyms'] += 1
            continue

    conn.commit()
    return stats


def main():
    import sys

    if len(sys.argv) < 2:
        print("Usage: import_nomenclature.py <nomenclature_file.txt>")
        sys.exit(1)

    filepath = Path(sys.argv[1])
    if not filepath.exists():
        print(f"File not found: {filepath}")
        sys.exit(1)

    conn = sqlite3.connect(DB_PATH)

    print(f"Importing nomenclature from: {filepath}")
    stats = import_nomenclature(filepath, conn)

    print("\nImport complete!")
    for key, value in stats.items():
        print(f"  {key}: {value}")

    conn.close()


if __name__ == '__main__':
    main()
