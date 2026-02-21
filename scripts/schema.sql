-- Ichneumonidae Database Schema
-- Designed to hold Taxapad data + updates from recent literature

-- ============================================
-- LITERATURE / SOURCES
-- ============================================
CREATE TABLE IF NOT EXISTS sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    citation_key TEXT UNIQUE,  -- e.g., "taxapad_2016", "Smith_2024"
    authors TEXT,
    year INTEGER,
    title TEXT,
    journal TEXT,
    volume TEXT,
    pages TEXT,
    doi TEXT,
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Insert Taxapad as the base source
INSERT OR IGNORE INTO sources (citation_key, authors, year, title, notes)
VALUES ('taxapad_2016', 'Yu, D.S., van Achterberg, C. & Horstmann, K.', 2016,
        'Taxapad 2016 - World Ichneumonoidea', 'Base dataset');

-- ============================================
-- CORE TAXONOMY
-- ============================================
CREATE TABLE IF NOT EXISTS subfamilies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    source_id INTEGER REFERENCES sources(id),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(name)
);

CREATE TABLE IF NOT EXISTS tribes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    subfamily_id INTEGER REFERENCES subfamilies(id),
    name TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    source_id INTEGER REFERENCES sources(id),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(name)
);

CREATE TABLE IF NOT EXISTS genera (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tribe_id INTEGER REFERENCES tribes(id),
    subfamily_id INTEGER REFERENCES subfamilies(id),  -- Direct subfamily link (always set)
    name TEXT NOT NULL,
    subgenus TEXT,  -- NULL if not a subgenus entry
    author TEXT,
    year INTEGER,
    type_species_id INTEGER,  -- Will be set after species are imported
    annotations TEXT,  -- JSON array: ["fossil", "homonym", etc.]
    source_id INTEGER REFERENCES sources(id),
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(name, subgenus)
);

CREATE TABLE IF NOT EXISTS species (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    genus_id INTEGER NOT NULL REFERENCES genera(id),
    epithet TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    original_genus TEXT,  -- If described in different genus
    status TEXT DEFAULT 'valid',  -- valid, synonym, homonym, uncertain
    annotations TEXT,  -- JSON array: ["fossil", "nomen nudum", etc.]
    source_id INTEGER REFERENCES sources(id),
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(genus_id, epithet)
);

CREATE TABLE IF NOT EXISTS subspecies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    species_id INTEGER NOT NULL REFERENCES species(id),
    epithet TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    original_genus TEXT,
    status TEXT DEFAULT 'valid',
    annotations TEXT,  -- JSON array: ["fossil", etc.]
    source_id INTEGER REFERENCES sources(id),
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(species_id, epithet)
);

-- ============================================
-- SYNONYMY
-- ============================================
CREATE TABLE IF NOT EXISTS genus_synonyms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    valid_genus_id INTEGER NOT NULL REFERENCES genera(id),
    synonym_name TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    annotations TEXT,  -- JSON array: ["homonym", "nomen nudum", etc.]
    source_id INTEGER REFERENCES sources(id),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(valid_genus_id, synonym_name)
);

CREATE TABLE IF NOT EXISTS species_synonyms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    valid_species_id INTEGER NOT NULL REFERENCES species(id),
    synonym_epithet TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    original_genus TEXT,
    annotations TEXT,  -- JSON array
    source_id INTEGER REFERENCES sources(id),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(valid_species_id, synonym_epithet, author)
);

CREATE TABLE IF NOT EXISTS subspecies_synonyms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    valid_subspecies_id INTEGER NOT NULL REFERENCES subspecies(id),
    synonym_epithet TEXT NOT NULL,
    author TEXT,
    year INTEGER,
    original_genus TEXT,
    annotations TEXT,
    source_id INTEGER REFERENCES sources(id),
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ============================================
-- DISTRIBUTION
-- ============================================
CREATE TABLE IF NOT EXISTS regions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    region_type TEXT,  -- country, state, province
    parent_region_id INTEGER REFERENCES regions(id),
    iso_code TEXT  -- ISO country/region codes if available
);

CREATE TABLE IF NOT EXISTS distributions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    species_id INTEGER NOT NULL REFERENCES species(id),
    region_id INTEGER NOT NULL REFERENCES regions(id),
    source_id INTEGER REFERENCES sources(id),
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(species_id, region_id)
);

-- ============================================
-- BIOLOGY / HOST RECORDS
-- ============================================
CREATE TABLE IF NOT EXISTS host_taxa (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    family TEXT,
    genus TEXT,
    species TEXT,
    plant_host TEXT,  -- If host was on specific plant
    notes TEXT,
    UNIQUE(family, genus, species, plant_host)
);

CREATE TABLE IF NOT EXISTS host_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    parasitoid_species_id INTEGER NOT NULL REFERENCES species(id),
    host_id INTEGER NOT NULL REFERENCES host_taxa(id),
    source_id INTEGER REFERENCES sources(id),
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(parasitoid_species_id, host_id)
);

-- ============================================
-- TYPE SPECIMENS
-- ============================================
CREATE TABLE IF NOT EXISTS type_designations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    genus_id INTEGER NOT NULL REFERENCES genera(id),
    type_species_id INTEGER REFERENCES species(id),
    designation_type TEXT,  -- original designation, subsequent designation, monotypy
    source_id INTEGER REFERENCES sources(id),
    notes TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(genus_id)
);

-- ============================================
-- CHANGE LOG (for tracking updates)
-- ============================================
CREATE TABLE IF NOT EXISTS change_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    record_id INTEGER NOT NULL,
    change_type TEXT NOT NULL,  -- insert, update, delete
    old_values TEXT,  -- JSON
    new_values TEXT,  -- JSON
    source_id INTEGER REFERENCES sources(id),
    changed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    notes TEXT
);

-- ============================================
-- TAXONOMIC CHANGES (semantic reclassification log)
-- ============================================
CREATE TABLE IF NOT EXISTS taxonomic_changes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id INTEGER NOT NULL REFERENCES sources(id),
    change_type TEXT NOT NULL,
    -- change_type values:
    --   'move_genus'       - genus moved to different tribe/subfamily
    --   'move_species'     - species transferred to different genus
    --   'promote_tribe'    - tribe elevated to subfamily rank
    --   'demote_subfamily' - subfamily reduced to tribe rank
    --   'merge_taxa'       - two taxa synonymized/merged
    --   'correction'       - Taxapad data was wrong (not a new taxonomic act)
    taxon_type TEXT NOT NULL,   -- 'subfamily', 'tribe', 'genus', 'species'
    taxon_name TEXT NOT NULL,   -- human-readable name for display/logs
    details TEXT NOT NULL,      -- JSON: change-type-specific data
    notes TEXT,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- ============================================
-- INDEXES for performance
-- ============================================
CREATE INDEX IF NOT EXISTS idx_genera_name ON genera(name);
CREATE INDEX IF NOT EXISTS idx_genera_tribe ON genera(tribe_id);
CREATE INDEX IF NOT EXISTS idx_species_genus ON species(genus_id);
CREATE INDEX IF NOT EXISTS idx_species_epithet ON species(epithet);
CREATE INDEX IF NOT EXISTS idx_distributions_species ON distributions(species_id);
CREATE INDEX IF NOT EXISTS idx_distributions_region ON distributions(region_id);
CREATE INDEX IF NOT EXISTS idx_host_records_parasitoid ON host_records(parasitoid_species_id);
CREATE INDEX IF NOT EXISTS idx_host_records_host ON host_records(host_id);
CREATE INDEX IF NOT EXISTS idx_genera_subfamily ON genera(subfamily_id);
CREATE INDEX IF NOT EXISTS idx_taxonomic_changes_type ON taxonomic_changes(change_type);

-- ============================================
-- VIEWS for convenience
-- ============================================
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
JOIN subfamilies sf ON g.subfamily_id = sf.id;

CREATE VIEW IF NOT EXISTS v_species_with_synonyms AS
SELECT
    s.id,
    g.name || ' ' || s.epithet as valid_name,
    s.author,
    GROUP_CONCAT(ss.synonym_epithet || ' ' || COALESCE(ss.author, ''), '; ') as synonyms
FROM species s
JOIN genera g ON s.genus_id = g.id
LEFT JOIN species_synonyms ss ON s.id = ss.valid_species_id
GROUP BY s.id;
