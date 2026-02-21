"""
Shared reclassification logic for taxonomic changes.

Used by both admin_app.py (GUI) and ichdb (CLI).
Each function takes a sqlite3 connection and performs the change,
recording it in both taxonomic_changes and change_log tables.
"""

import json


def _log_change(cur, table_name, record_id, change_type, old_values, new_values, source_id, notes=None):
    """Insert a record into the change_log audit trail."""
    cur.execute("""
        INSERT INTO change_log (table_name, record_id, change_type, old_values, new_values, source_id, notes)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (table_name, record_id, change_type,
          json.dumps(old_values) if old_values else None,
          json.dumps(new_values) if new_values else None,
          source_id, notes))


def _record_taxonomic_change(cur, source_id, change_type, taxon_type, taxon_name, details, notes=None):
    """Insert a record into the taxonomic_changes table."""
    cur.execute("""
        INSERT INTO taxonomic_changes (source_id, change_type, taxon_type, taxon_name, details, notes)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (source_id, change_type, taxon_type, taxon_name, json.dumps(details), notes))


def move_genus(conn, genus_id, new_tribe_id, new_subfamily_id, source_id, notes=None, is_correction=False):
    """
    Move a genus to a different tribe and/or subfamily.

    Args:
        genus_id: ID of the genus to move
        new_tribe_id: New tribe ID (None for tribeless placement)
        new_subfamily_id: New subfamily ID (required)
        source_id: Source publication ID
        notes: Optional explanation
        is_correction: If True, flags as a Taxapad correction rather than a taxonomic act
    """
    cur = conn.cursor()

    # Get current placement
    cur.execute("SELECT name, tribe_id, subfamily_id FROM genera WHERE id = ?", (genus_id,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"Genus id={genus_id} not found")
    genus_name, old_tribe_id, old_subfamily_id = row

    # Update the genus
    cur.execute("""
        UPDATE genera SET tribe_id = ?, subfamily_id = ?, updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
    """, (new_tribe_id, new_subfamily_id, genus_id))

    # Record in change_log
    _log_change(cur, "genera", genus_id, "update",
                {"tribe_id": old_tribe_id, "subfamily_id": old_subfamily_id},
                {"tribe_id": new_tribe_id, "subfamily_id": new_subfamily_id},
                source_id, notes)

    # Record taxonomic change
    change_type = "correction" if is_correction else "move_genus"
    details = {
        "genus_id": genus_id,
        "old_tribe_id": old_tribe_id,
        "new_tribe_id": new_tribe_id,
        "old_subfamily_id": old_subfamily_id,
        "new_subfamily_id": new_subfamily_id,
    }
    if is_correction:
        details["reason"] = notes or "Taxapad correction"
    _record_taxonomic_change(cur, source_id, change_type, "genus", genus_name, details, notes)

    conn.commit()
    return {"genus": genus_name, "change_type": change_type}


def move_species(conn, species_id, new_genus_id, source_id, notes=None, is_correction=False):
    """
    Transfer a species to a different genus.

    Args:
        species_id: ID of the species to move
        new_genus_id: ID of the new genus
        source_id: Source publication ID
        notes: Optional explanation
        is_correction: If True, flags as a Taxapad correction
    """
    cur = conn.cursor()

    # Get current placement
    cur.execute("""
        SELECT s.epithet, s.genus_id, s.original_genus, g.name as genus_name
        FROM species s JOIN genera g ON s.genus_id = g.id
        WHERE s.id = ?
    """, (species_id,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"Species id={species_id} not found")
    epithet, old_genus_id, original_genus, old_genus_name = row

    # Get new genus name
    cur.execute("SELECT name FROM genera WHERE id = ?", (new_genus_id,))
    new_genus_row = cur.fetchone()
    if not new_genus_row:
        raise ValueError(f"Target genus id={new_genus_id} not found")
    new_genus_name = new_genus_row[0]

    # Update the species
    update_fields = {"genus_id": new_genus_id}
    # Preserve original_genus if not already set
    if not original_genus:
        update_fields["original_genus"] = old_genus_name
        cur.execute("""
            UPDATE species SET genus_id = ?, original_genus = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (new_genus_id, old_genus_name, species_id))
    else:
        cur.execute("""
            UPDATE species SET genus_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
        """, (new_genus_id, species_id))

    # Record in change_log
    _log_change(cur, "species", species_id, "update",
                {"genus_id": old_genus_id},
                {"genus_id": new_genus_id},
                source_id, notes)

    # Record taxonomic change
    change_type = "correction" if is_correction else "move_species"
    species_display = f"{old_genus_name} {epithet}"
    details = {
        "species_id": species_id,
        "epithet": epithet,
        "old_genus_id": old_genus_id,
        "old_genus_name": old_genus_name,
        "new_genus_id": new_genus_id,
        "new_genus_name": new_genus_name,
    }
    if is_correction:
        details["reason"] = notes or "Taxapad correction"
    _record_taxonomic_change(cur, source_id, change_type, "species", species_display, details, notes)

    conn.commit()
    return {"species": f"{new_genus_name} {epithet}", "change_type": change_type}


def promote_tribe(conn, tribe_id, sf_author, sf_year, source_id, notes=None):
    """
    Promote a tribe to subfamily rank.

    Creates a new subfamily, moves all genera from the tribe into it (tribeless),
    and deletes the old tribe record.

    Args:
        tribe_id: ID of the tribe to promote
        sf_author: Author of the new subfamily
        sf_year: Year of the new subfamily
        source_id: Source publication ID
        notes: Optional explanation
    """
    cur = conn.cursor()

    # Get tribe info
    cur.execute("SELECT name, subfamily_id FROM tribes WHERE id = ?", (tribe_id,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"Tribe id={tribe_id} not found")
    tribe_name, old_subfamily_id = row

    # Derive subfamily name: tribe ending -INI -> subfamily ending -INAE
    # e.g., PHYGADEUONTINI -> PHYGADEUONTINAE
    sf_name = tribe_name
    if sf_name.upper().endswith("INI"):
        sf_name = sf_name[:-1] + "NAE"  # -INI -> -INAE
    elif sf_name.upper().endswith("INI"):
        sf_name = sf_name[:-3] + "INAE"

    # Create the new subfamily
    cur.execute("""
        INSERT INTO subfamilies (name, author, year, source_id)
        VALUES (?, ?, ?, ?)
    """, (sf_name.upper(), sf_author, sf_year, source_id))
    new_sf_id = cur.lastrowid

    # Get all genera under this tribe
    cur.execute("SELECT id, name FROM genera WHERE tribe_id = ?", (tribe_id,))
    genera = cur.fetchall()
    genera_ids = [g[0] for g in genera]
    genera_names = [g[1] for g in genera]

    # Move genera: set subfamily_id to new subfamily, clear tribe_id
    if genera_ids:
        placeholders = ",".join("?" * len(genera_ids))
        cur.execute(f"""
            UPDATE genera SET tribe_id = NULL, subfamily_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id IN ({placeholders})
        """, [new_sf_id] + genera_ids)

    # Log each genus move
    for gid in genera_ids:
        _log_change(cur, "genera", gid, "update",
                    {"tribe_id": tribe_id, "subfamily_id": old_subfamily_id},
                    {"tribe_id": None, "subfamily_id": new_sf_id},
                    source_id, f"Tribe {tribe_name} promoted to subfamily {sf_name}")

    # Delete the old tribe
    cur.execute("DELETE FROM tribes WHERE id = ?", (tribe_id,))

    # Record taxonomic change
    details = {
        "old_tribe_id": tribe_id,
        "old_tribe_name": tribe_name,
        "new_subfamily_id": new_sf_id,
        "new_subfamily_name": sf_name.upper(),
        "old_subfamily_id": old_subfamily_id,
        "genera_moved": genera_ids,
        "genera_names": genera_names,
    }
    _record_taxonomic_change(cur, source_id, "promote_tribe", "tribe", tribe_name, details, notes)

    conn.commit()
    return {
        "tribe": tribe_name,
        "new_subfamily": sf_name.upper(),
        "genera_moved": len(genera_ids),
    }


def demote_subfamily(conn, subfamily_id, target_subfamily_id, tribe_author, tribe_year, source_id, notes=None):
    """
    Demote a subfamily to tribe rank within another subfamily.

    Creates a new tribe under the target subfamily, moves all genera into it,
    and deletes the old subfamily record.

    Args:
        subfamily_id: ID of the subfamily to demote
        target_subfamily_id: ID of the subfamily to place the new tribe under
        tribe_author: Author of the new tribe
        tribe_year: Year of the new tribe
        source_id: Source publication ID
        notes: Optional explanation
    """
    cur = conn.cursor()

    # Get subfamily info
    cur.execute("SELECT name FROM subfamilies WHERE id = ?", (subfamily_id,))
    row = cur.fetchone()
    if not row:
        raise ValueError(f"Subfamily id={subfamily_id} not found")
    sf_name = row[0]

    # Get target subfamily name
    cur.execute("SELECT name FROM subfamilies WHERE id = ?", (target_subfamily_id,))
    target_row = cur.fetchone()
    if not target_row:
        raise ValueError(f"Target subfamily id={target_subfamily_id} not found")

    # Derive tribe name: -INAE -> -INI
    tribe_name = sf_name
    if tribe_name.upper().endswith("INAE"):
        tribe_name = tribe_name[:-2] + "I"  # -INAE -> -INI

    # Create the new tribe
    cur.execute("""
        INSERT INTO tribes (subfamily_id, name, author, year, source_id)
        VALUES (?, ?, ?, ?, ?)
    """, (target_subfamily_id, tribe_name.upper(), tribe_author, tribe_year, source_id))
    new_tribe_id = cur.lastrowid

    # Get all genera under this subfamily
    cur.execute("SELECT id, name FROM genera WHERE subfamily_id = ?", (subfamily_id,))
    genera = cur.fetchall()
    genera_ids = [g[0] for g in genera]
    genera_names = [g[1] for g in genera]

    # Move genera: set tribe_id to new tribe, subfamily_id to target subfamily
    if genera_ids:
        placeholders = ",".join("?" * len(genera_ids))
        cur.execute(f"""
            UPDATE genera SET tribe_id = ?, subfamily_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id IN ({placeholders})
        """, [new_tribe_id, target_subfamily_id] + genera_ids)

    # Log each genus move
    for gid in genera_ids:
        _log_change(cur, "genera", gid, "update",
                    {"tribe_id": None, "subfamily_id": subfamily_id},
                    {"tribe_id": new_tribe_id, "subfamily_id": target_subfamily_id},
                    source_id, f"Subfamily {sf_name} demoted to tribe {tribe_name}")

    # Delete any existing tribes under the old subfamily (they should be empty)
    cur.execute("SELECT id, name FROM tribes WHERE subfamily_id = ?", (subfamily_id,))
    old_tribes = cur.fetchall()
    for old_tid, old_tname in old_tribes:
        # Check if any genera still reference this tribe
        cur.execute("SELECT COUNT(*) FROM genera WHERE tribe_id = ?", (old_tid,))
        if cur.fetchone()[0] == 0:
            cur.execute("DELETE FROM tribes WHERE id = ?", (old_tid,))

    # Delete the old subfamily
    cur.execute("DELETE FROM subfamilies WHERE id = ?", (subfamily_id,))

    # Record taxonomic change
    details = {
        "old_subfamily_id": subfamily_id,
        "old_subfamily_name": sf_name,
        "new_tribe_id": new_tribe_id,
        "new_tribe_name": tribe_name.upper(),
        "target_subfamily_id": target_subfamily_id,
        "target_subfamily_name": target_row[0],
        "genera_moved": genera_ids,
        "genera_names": genera_names,
    }
    _record_taxonomic_change(cur, source_id, "demote_subfamily", "subfamily", sf_name, details, notes)

    conn.commit()
    return {
        "subfamily": sf_name,
        "new_tribe": tribe_name.upper(),
        "target_subfamily": target_row[0],
        "genera_moved": len(genera_ids),
    }


def merge_tribes(conn, source_tribe_id, surviving_tribe_id, source_id, notes=None):
    """
    Merge one tribe into another (the source tribe is absorbed).

    All genera from the source tribe are moved to the surviving tribe,
    then the source tribe is deleted.

    Args:
        source_tribe_id: ID of the tribe being absorbed
        surviving_tribe_id: ID of the tribe that persists
        source_id: Source publication ID
        notes: Optional explanation
    """
    cur = conn.cursor()

    # Get tribe info
    cur.execute("SELECT name, subfamily_id FROM tribes WHERE id = ?", (source_tribe_id,))
    src = cur.fetchone()
    if not src:
        raise ValueError(f"Source tribe id={source_tribe_id} not found")
    src_name, src_sf_id = src

    cur.execute("SELECT name, subfamily_id FROM tribes WHERE id = ?", (surviving_tribe_id,))
    surv = cur.fetchone()
    if not surv:
        raise ValueError(f"Surviving tribe id={surviving_tribe_id} not found")
    surv_name, surv_sf_id = surv

    # Get genera to move
    cur.execute("SELECT id, name FROM genera WHERE tribe_id = ?", (source_tribe_id,))
    genera = cur.fetchall()
    genera_ids = [g[0] for g in genera]
    genera_names = [g[1] for g in genera]

    # Move genera
    if genera_ids:
        placeholders = ",".join("?" * len(genera_ids))
        cur.execute(f"""
            UPDATE genera SET tribe_id = ?, subfamily_id = ?, updated_at = CURRENT_TIMESTAMP
            WHERE id IN ({placeholders})
        """, [surviving_tribe_id, surv_sf_id] + genera_ids)

    # Log each genus move
    for gid in genera_ids:
        _log_change(cur, "genera", gid, "update",
                    {"tribe_id": source_tribe_id, "subfamily_id": src_sf_id},
                    {"tribe_id": surviving_tribe_id, "subfamily_id": surv_sf_id},
                    source_id, f"Tribe {src_name} merged into {surv_name}")

    # Delete source tribe
    cur.execute("DELETE FROM tribes WHERE id = ?", (source_tribe_id,))

    # Record taxonomic change
    details = {
        "merged_tribe_id": source_tribe_id,
        "merged_tribe_name": src_name,
        "surviving_tribe_id": surviving_tribe_id,
        "surviving_tribe_name": surv_name,
        "genera_moved": genera_ids,
        "genera_names": genera_names,
    }
    _record_taxonomic_change(cur, source_id, "merge_taxa", "tribe",
                             f"{src_name} -> {surv_name}", details, notes)

    conn.commit()
    return {
        "merged": src_name,
        "into": surv_name,
        "genera_moved": len(genera_ids),
    }


def get_recent_changes(conn, limit=50):
    """Return recent taxonomic changes for display."""
    cur = conn.cursor()
    cur.execute("""
        SELECT tc.id, tc.change_type, tc.taxon_type, tc.taxon_name,
               tc.details, tc.notes, tc.applied_at,
               s.citation_key, s.authors, s.year
        FROM taxonomic_changes tc
        JOIN sources s ON tc.source_id = s.id
        ORDER BY tc.applied_at DESC
        LIMIT ?
    """, (limit,))
    return [dict(zip(
        ["id", "change_type", "taxon_type", "taxon_name", "details", "notes",
         "applied_at", "citation_key", "authors", "year"],
        row
    )) for row in cur.fetchall()]
