#!/usr/bin/env python3
"""
Ichneumonidae Database Admin - Flask Web Interface

Run with: python admin_app.py
Then open: http://localhost:5000
"""

import sqlite3
import json
import sys
import requests
from flask import Flask, render_template_string, request, jsonify, redirect, url_for
from pathlib import Path

# Add scripts/ to path for shared modules
sys.path.insert(0, str(Path(__file__).parent / "scripts"))
from reclassify import (move_genus, move_species, promote_tribe,
                         demote_subfamily, merge_tribes, get_recent_changes)

app = Flask(__name__)

# Database path
DB_PATH = Path(__file__).parent / "data" / "ichneumonidae.db"

# Zotero database path (reads directly from Zotero's SQLite)
# Order matters - check the one with your library first!
ZOTERO_DB_PATHS = [
    Path("/home/brandon/Zotero_2022-09-25/zotero.sqlite"),  # Your main library
    Path("/home/brandon/snap/zotero-snap/common/Zotero/zotero.sqlite"),
    Path.home() / "Zotero" / "zotero.sqlite",
]


COUNTRY_ALIASES = {
    "United States": "U.S.A.", "United States of America": "U.S.A.",
    "USA": "U.S.A.", "US": "U.S.A.", "U.S.": "U.S.A.",
    "UK": "United Kingdom", "Great Britain": "United Kingdom",
    "Russian Federation": "Russia",
    "South Korea": "Korea South", "North Korea": "Korea North",
    "Czechia": "Czech Republic",
    "Ivory Coast": "Cote d'Ivoire",
}


def resolve_region(country, state=None):
    """Map (country, optional subdivision) to canonical DB region name."""
    canonical = COUNTRY_ALIASES.get(country, country)
    if not state:
        return canonical
    return f"{canonical}-{state}"


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_zotero_db():
    """Find and connect to Zotero database."""
    for path in ZOTERO_DB_PATHS:
        if path.exists():
            # Open in immutable mode to avoid locking conflicts with running Zotero
            conn = sqlite3.connect(f"file:{path}?immutable=1", uri=True)
            conn.row_factory = sqlite3.Row
            return conn
    return None


# ============== Zotero Integration ==============

def search_zotero(query):
    """Search Zotero library directly from its SQLite database."""
    conn = get_zotero_db()
    if not conn:
        return None

    try:
        cur = conn.cursor()
        pattern = f"%{query}%"

        # Search items by title or creator
        cur.execute("""
            SELECT DISTINCT
                i.itemID,
                i.key,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'title') as title,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'date') as date,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'abstractNote') as abstract,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'publicationTitle') as journal,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'volume') as volume,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'pages') as pages,
                (SELECT value FROM itemData id
                 JOIN itemDataValues idv ON id.valueID = idv.valueID
                 JOIN fields f ON id.fieldID = f.fieldID
                 WHERE id.itemID = i.itemID AND f.fieldName = 'DOI') as doi,
                it.typeName
            FROM items i
            JOIN itemTypes it ON i.itemTypeID = it.itemTypeID
            WHERE i.itemID IN (
                SELECT id.itemID FROM itemData id
                JOIN itemDataValues idv ON id.valueID = idv.valueID
                WHERE idv.value LIKE ?
            )
            OR i.itemID IN (
                SELECT ic.itemID FROM itemCreators ic
                JOIN creators c ON ic.creatorID = c.creatorID
                WHERE c.lastName LIKE ? OR c.firstName LIKE ?
            )
            LIMIT 15
        """, (pattern, pattern, pattern))

        items = cur.fetchall()
        results = []

        for item in items:
            if item['typeName'] not in ['journalArticle', 'book', 'bookSection', 'thesis', 'conferencePaper']:
                continue

            # Get creators for this item
            cur.execute("""
                SELECT c.lastName, c.firstName, ct.creatorType
                FROM itemCreators ic
                JOIN creators c ON ic.creatorID = c.creatorID
                JOIN creatorTypes ct ON ic.creatorTypeID = ct.creatorTypeID
                WHERE ic.itemID = ?
                ORDER BY ic.orderIndex
            """, (item['itemID'],))
            creators = cur.fetchall()

            authors = ", ".join(c['lastName'] for c in creators if c['lastName'])
            first_author = creators[0]['lastName'] if creators else ""

            # Extract year from date
            date_str = item['date'] or ""
            year = ""
            import re
            year_match = re.search(r'(\d{4})', date_str)
            if year_match:
                year = year_match.group(1)

            results.append({
                "key": item['key'],
                "title": item['title'] or "",
                "authors": authors,
                "year": year,
                "citation_key": f"{first_author}{year}",
                "journal": item['journal'] or "",
                "volume": item['volume'] or "",
                "pages": item['pages'] or "",
                "doi": item['doi'] or "",
                "abstract": item['abstract'] or "",
            })

        conn.close()
        return results

    except sqlite3.OperationalError as e:
        conn.close()
        if "locked" in str(e):
            return "locked"
        return None
    except Exception as e:
        conn.close()
        return None


# ============== HTML Templates ==============

BASE_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>Ichneumonidae DB Admin</title>
    <style>
        * { box-sizing: border-box; }
        body {
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
            max-width: 900px;
            margin: 0 auto;
            padding: 20px;
            background: #f5f5f5;
        }
        h1 { color: #2c5530; }
        h2 { color: #3d7344; border-bottom: 2px solid #3d7344; padding-bottom: 5px; }
        nav { background: #2c5530; padding: 10px 20px; margin: -20px -20px 20px; }
        nav a { color: white; text-decoration: none; margin-right: 20px; }
        nav a:hover { text-decoration: underline; }
        .card { background: white; padding: 20px; margin: 15px 0; border-radius: 8px; box-shadow: 0 2px 4px rgba(0,0,0,0.1); }
        label { display: block; margin: 10px 0 5px; font-weight: 600; }
        input, select, textarea {
            width: 100%; padding: 8px; border: 1px solid #ccc; border-radius: 4px;
            font-size: 14px;
        }
        input:focus, select:focus, textarea:focus { border-color: #3d7344; outline: none; }
        button {
            background: #3d7344; color: white; padding: 10px 20px;
            border: none; border-radius: 4px; cursor: pointer; margin-top: 15px;
            font-size: 14px;
        }
        button:hover { background: #2c5530; }
        .success { background: #d4edda; color: #155724; padding: 10px; border-radius: 4px; margin: 10px 0; }
        .error { background: #f8d7da; color: #721c24; padding: 10px; border-radius: 4px; margin: 10px 0; }
        .zotero-results { max-height: 300px; overflow-y: auto; }
        .zotero-item {
            padding: 10px; border: 1px solid #ddd; margin: 5px 0; border-radius: 4px;
            cursor: pointer;
        }
        .zotero-item:hover { background: #f0f0f0; }
        .zotero-item .title { font-weight: 600; }
        .zotero-item .meta { color: #666; font-size: 12px; }
        .zotero-item .abstract { font-size: 11px; color: #888; margin-top: 5px; max-height: 60px; overflow: hidden; }
        .stats-grid { display: grid; grid-template-columns: repeat(4, 1fr); gap: 15px; }
        .stat-card { background: #e8f5e9; padding: 15px; border-radius: 8px; text-align: center; }
        .stat-card .number { font-size: 24px; font-weight: bold; color: #2c5530; }
        .stat-card .label { color: #666; }
        pre { background: #f8f8f8; padding: 15px; border-radius: 4px; overflow-x: auto; font-size: 12px; }
        .inline-form { display: flex; gap: 10px; align-items: end; }
        .inline-form > div { flex: 1; }
        .inline-form button { margin-top: 0; }
        #batch-preview { margin-top: 15px; }
        .batch-item { background: #f8f8f8; padding: 10px; margin: 5px 0; border-radius: 4px; border-left: 3px solid #3d7344; }
    </style>
</head>
<body>
    <nav>
        <a href="/">Dashboard</a>
        <a href="/browse">Browse</a>
        <a href="/explore">Explore</a>
        <a href="/add-source">Add Source</a>
        <a href="/add-genus">Add Genus</a>
        <a href="/add-species">Add Species</a>
        <a href="/add-synonym">Add Synonym</a>
        <a href="/add-distribution">Add Distribution</a>
        <a href="/manage-regions">Regions</a>
        <a href="/add-host">Add Host</a>
        <a href="/batch">Batch Import</a>
        <a href="/reclassify">Reclassify</a>
        <a href="/export">Export</a>
    </nav>
    {% block content %}{% endblock %}
</body>
</html>
"""

DASHBOARD_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Ichneumonidae Database Admin</h1>

<div class="stats-grid">
    {% for stat in stats %}
    <div class="stat-card">
        <div class="number">{{ stat.count | default(0) }}</div>
        <div class="label">{{ stat.label }}</div>
    </div>
    {% endfor %}
</div>

<div class="card">
    <h2>Quick Search</h2>
    <form action="/search" method="get" class="inline-form">
        <div><input type="text" name="q" placeholder="Search genera or species..."></div>
        <button type="submit">Search</button>
    </form>
</div>

<div class="card">
    <h2>Recent Sources</h2>
    <table style="width:100%">
        {% for src in recent_sources %}
        <tr>
            <td><strong>{{ src.citation_key }}</strong></td>
            <td>{{ src.authors }}, {{ src.year }}</td>
            <td style="color:#666">{{ src.title[:60] }}...</td>
        </tr>
        {% endfor %}
    </table>
</div>
""")

BROWSE_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<style>
  body { max-width: none !important; padding: 0 !important; }
  nav { margin: 0 !important; }
  .browse-layout { display: flex; height: calc(100vh - 44px); }
  .tree-panel { width: 38%; min-width: 320px; border-right: 1px solid #ddd; overflow-y: auto; padding: 12px; display: flex; flex-direction: column; }
  .detail-panel { flex: 1; overflow-y: auto; padding: 20px; }
  .tree-search { width: 100%; padding: 8px 10px; border: 1px solid #ccc; border-radius: 4px; font-size: 14px; margin-bottom: 10px; }
  .tree-search:focus { border-color: #3d7344; outline: none; }
  .tree-scroll { flex: 1; overflow-y: auto; }
  .tree-list { list-style: none; margin: 0; padding: 0; }
  .tree-node { margin: 1px 0; }
  .tree-children { padding-left: 18px; list-style: none; margin: 0; }
  .tree-row { display: flex; align-items: center; gap: 6px; padding: 3px 6px; border-radius: 4px; cursor: pointer; }
  .tree-row:hover { background: #e8f5e9; }
  .tree-row.selected { background: #c8e6c9; font-weight: 600; }
  .tree-toggle { width: 16px; text-align: center; font-size: 10px; color: #888; flex-shrink: 0; }
  .tree-label { flex: 1; font-size: 13px; }
  .tree-label.sf { font-weight: 700; text-transform: uppercase; font-size: 12px; color: #2c5530; }
  .tree-label.tribe { font-weight: 600; font-size: 12px; color: #3d7344; font-style: italic; }
  .tree-label.genus { font-style: italic; }
  .tree-label.genus-untribed { font-style: italic; color: #666; }
  .tree-count { font-size: 11px; color: #999; white-space: nowrap; }
  .detail-loading { color: #888; font-style: italic; padding: 40px 0; text-align: center; }
  .detail-section { margin-bottom: 20px; }
  .detail-section h3 { color: #3d7344; border-bottom: 1px solid #eee; padding-bottom: 4px; margin-bottom: 10px; font-size: 15px; }
  .detail-title { font-size: 20px; color: #2c5530; margin-bottom: 4px; }
  .detail-subtitle { color: #666; font-size: 13px; margin-bottom: 16px; }
  .status-badge { display: inline-block; padding: 2px 8px; border-radius: 10px; font-size: 12px; font-weight: 600; }
  .status-valid { background: #c8e6c9; color: #1b5e20; }
  .status-synonym { background: #ffecb3; color: #7a5000; }
  .taxon-path { font-size: 12px; color: #888; margin-bottom: 12px; }
  .taxon-path a { color: #3d7344; cursor: pointer; text-decoration: underline; }
  .species-list { max-height: 300px; overflow-y: auto; border: 1px solid #eee; border-radius: 4px; padding: 4px 0; }
  .species-item { padding: 3px 10px; font-size: 13px; cursor: pointer; }
  .species-item:hover { background: #f0f7f0; color: #2c5530; }
  .genus-item { padding: 3px 10px; font-size: 13px; cursor: pointer; }
  .genus-item:hover { background: #f0f7f0; }
  .info-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 6px 20px; font-size: 13px; }
  .info-grid dt { color: #666; }
  .info-grid dd { margin: 0; font-weight: 500; }
  .dist-list { font-size: 13px; columns: 2; }
  .dist-list li { margin-bottom: 2px; }
  .host-table { width: 100%; font-size: 13px; border-collapse: collapse; }
  .host-table td { padding: 3px 8px; border-bottom: 1px solid #f0f0f0; }
  .search-section { margin-bottom: 16px; }
  .search-section-title { font-size: 11px; font-weight: 700; text-transform: uppercase; color: #888; padding: 4px 6px; }
  .search-hit { padding: 4px 8px; border-radius: 4px; cursor: pointer; font-size: 13px; }
  .search-hit:hover { background: #e8f5e9; }
  .search-hit-context { font-size: 11px; color: #999; }
  .empty-detail { color: #aaa; text-align: center; padding: 60px 20px; font-size: 14px; }
</style>

<div class="browse-layout">
  <div class="tree-panel">
    <input class="tree-search" id="tree-search" type="search" placeholder="Search taxa..." autocomplete="off">
    <div class="tree-scroll" id="tree-container">
      <ul class="tree-list" id="tree-root">
        <li style="color:#aaa;padding:8px">Loading…</li>
      </ul>
    </div>
  </div>
  <div class="detail-panel" id="detail-panel">
    <div class="empty-detail">Select a taxon from the tree to view details.</div>
  </div>
</div>

<script>
// type strings for onclick attribute use (no quoting issues)
var TYPES = {sf: 'subfamily', tr: 'tribe', g: 'genus', sp: 'species'};

// ── helpers ───────────────────────────────────────────────────────────────────
function esc(s) {
  if (s == null) return '';
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function italicName(name) {
  return '<em>' + esc(name) + '</em>';
}

function formatSpeciesName(genus, epithet, author, year, origGenus) {
  let s = '<em>' + esc(genus) + ' ' + esc(epithet) + '</em>';
  if (origGenus && origGenus !== genus) s += ' <em>' + esc(origGenus) + '</em>';
  if (author) { s += ' ' + esc(author); if (year) s += ', ' + esc(year); }
  return s;
}

// ── tree state ────────────────────────────────────────────────────────────────
let selectedRow = null;

function setSelected(rowEl) {
  if (selectedRow) selectedRow.classList.remove('selected');
  selectedRow = rowEl;
  if (rowEl) rowEl.classList.add('selected');
}

// ── init tree ─────────────────────────────────────────────────────────────────
function initTree() {
  fetch('/api/browse/tree')
    .then(r => r.json())
    .then(data => {
      const ul = document.getElementById('tree-root');
      ul.innerHTML = '';
      data.forEach(sf => {
        ul.appendChild(makeSubfamilyNode(sf));
      });
    });
}

function makeSubfamilyNode(sf) {
  const li = document.createElement('li');
  li.className = 'tree-node';
  li.dataset.type = 'subfamily';
  li.dataset.id = sf.id;
  li.dataset.loaded = 'false';

  const row = document.createElement('div');
  row.className = 'tree-row';
  row.innerHTML = '<span class="tree-toggle">▶</span>'
    + '<span class="tree-label sf" data-type="subfamily" data-id="' + sf.id + '">' + esc(sf.name) + '</span>'
    + '<span class="tree-count">' + sf.genera_count + ' gen · ' + sf.species_count + ' spp</span>';
  row.addEventListener('click', function(e) {
    e.stopPropagation();
    selectTaxon('subfamily', sf.id, row);
    toggleNode(li);
  });
  li.appendChild(row);

  const children = document.createElement('ul');
  children.className = 'tree-children';
  children.style.display = 'none';
  li.appendChild(children);

  return li;
}

function toggleNode(li) {
  const children = li.querySelector('.tree-children');
  const toggle = li.querySelector('.tree-toggle');
  if (!children) return;

  if (children.style.display === 'none') {
    children.style.display = '';
    if (toggle) toggle.textContent = '▼';
    if (li.dataset.loaded === 'false') {
      li.dataset.loaded = 'loading';
      const type = li.dataset.type;
      const id = li.dataset.id;
      if (type === 'subfamily') {
        fetchSubfamilyChildren(id, children, li);
      } else if (type === 'tribe') {
        fetchTribeChildren(id, children, li);
      } else if (type === 'genus') {
        fetchGenusChildren(id, children, li);
      }
    }
  } else {
    children.style.display = 'none';
    if (toggle) toggle.textContent = '▶';
  }
}

function fetchSubfamilyChildren(sfId, ul, li) {
  ul.innerHTML = '<li style="color:#aaa;padding:4px 8px;font-size:12px">Loading…</li>';
  fetch('/api/browse/subfamily/' + sfId)
    .then(r => r.json())
    .then(data => {
      ul.innerHTML = '';
      data.tribes.forEach(t => ul.appendChild(makeTribeNode(t)));
      data.genera.forEach(g => ul.appendChild(makeGenusNode(g, true)));
      li.dataset.loaded = 'true';
    });
}

function makeTribeNode(t) {
  const li = document.createElement('li');
  li.className = 'tree-node';
  li.dataset.type = 'tribe';
  li.dataset.id = t.id;
  li.dataset.loaded = 'false';

  const row = document.createElement('div');
  row.className = 'tree-row';
  row.innerHTML = '<span class="tree-toggle">▶</span>'
    + '<span class="tree-label tribe" data-type="tribe" data-id="' + t.id + '">' + esc(t.name) + '</span>'
    + '<span class="tree-count">' + t.genera_count + ' gen · ' + t.species_count + ' spp</span>';
  row.addEventListener('click', function(e) {
    e.stopPropagation();
    selectTaxon('tribe', t.id, row);
    toggleNode(li);
  });
  li.appendChild(row);

  const children = document.createElement('ul');
  children.className = 'tree-children';
  children.style.display = 'none';
  li.appendChild(children);

  return li;
}

function fetchTribeChildren(tribeId, ul, li) {
  ul.innerHTML = '<li style="color:#aaa;padding:4px 8px;font-size:12px">Loading…</li>';
  fetch('/api/browse/tribe/' + tribeId)
    .then(r => r.json())
    .then(data => {
      ul.innerHTML = '';
      data.forEach(g => ul.appendChild(makeGenusNode(g, false)));
      li.dataset.loaded = 'true';
    });
}

function makeGenusNode(g, untribed) {
  const li = document.createElement('li');
  li.className = 'tree-node';
  li.dataset.type = 'genus';
  li.dataset.id = g.id;
  li.dataset.loaded = 'false';

  const labelClass = untribed ? 'genus-untribed' : 'genus';
  const row = document.createElement('div');
  row.className = 'tree-row';
  row.innerHTML = '<span class="tree-toggle">▶</span>'
    + '<span class="tree-label ' + labelClass + '" data-type="genus" data-id="' + g.id + '">' + esc(g.name) + '</span>'
    + '<span class="tree-count">' + g.species_count + ' spp</span>';
  row.addEventListener('click', function(e) {
    e.stopPropagation();
    selectTaxon('genus', g.id, row);
    toggleNode(li);
  });
  li.appendChild(row);

  const children = document.createElement('ul');
  children.className = 'tree-children';
  children.style.display = 'none';
  li.appendChild(children);

  return li;
}

function fetchGenusChildren(genusId, ul, li) {
  ul.innerHTML = '<li style="color:#aaa;padding:4px 8px;font-size:12px">Loading…</li>';
  fetch('/api/browse/genus/' + genusId)
    .then(r => r.json())
    .then(data => {
      ul.innerHTML = '';
      data.forEach(sp => {
        const sli = document.createElement('li');
        sli.className = 'tree-node';
        const row = document.createElement('div');
        row.className = 'tree-row';
        row.innerHTML = '<span class="tree-toggle" style="color:#ccc">•</span>'
          + '<span class="tree-label species" data-type="species" data-id="' + sp.id + '">'
          + '<em>' + esc(sp.epithet) + '</em>'
          + (sp.author ? ' <span style="color:#999;font-style:normal;font-size:11px">' + esc(sp.author) + (sp.year ? ', ' + esc(sp.year) : '') + '</span>' : '')
          + '</span>';
        row.addEventListener('click', function(e) {
          e.stopPropagation();
          selectTaxon('species', sp.id, row);
        });
        sli.appendChild(row);
        ul.appendChild(sli);
      });
      li.dataset.loaded = 'true';
    });
}

// ── detail panel ──────────────────────────────────────────────────────────────
function selectTaxon(type, id, rowEl) {
  setSelected(rowEl);
  const panel = document.getElementById('detail-panel');
  panel.innerHTML = '<div class="detail-loading">Loading…</div>';
  fetch('/api/browse/detail/' + type + '/' + id)
    .then(r => r.json())
    .then(data => renderDetail(data))
    .catch(() => { panel.innerHTML = '<div class="detail-loading">Error loading detail.</div>'; });
}

function renderDetail(data) {
  const panel = document.getElementById('detail-panel');
  const t = data.type;
  let html = '';

  if (t === 'subfamily') {
    html += '<div class="detail-title">' + esc(data.name) + '</div>';
    html += '<div class="detail-subtitle">Subfamily' + (data.author ? ' · ' + esc(data.author) + (data.year ? ', ' + data.year : '') : '') + '</div>';
    html += '<dl class="info-grid">';
    html += '<dt>Total genera</dt><dd>' + esc(data.total_genera) + '</dd>';
    html += '<dt>Total species</dt><dd>' + esc(data.total_species) + '</dd>';
    if (data.untribed_genera > 0) html += '<dt>Untribed genera</dt><dd>' + data.untribed_genera + '</dd>';
    html += '</dl>';
    if (data.tribes && data.tribes.length) {
      html += '<div class="detail-section"><h3>Tribes (' + data.tribes.length + ')</h3><div class="species-list">';
      data.tribes.forEach(tr => {
        html += '<div class="genus-item" onclick="selectTaxonById(TYPES.tr,' + tr.id + ')">'
          + '<em>' + esc(tr.name) + '</em>'
          + ' <span style="color:#999;font-size:11px">' + tr.genera_count + ' gen · ' + tr.species_count + ' spp</span></div>';
      });
      html += '</div></div>';
    }

  } else if (t === 'tribe') {
    html += '<div class="detail-title"><em>' + esc(data.name) + '</em></div>';
    html += '<div class="detail-subtitle">Tribe' + (data.author ? ' · ' + esc(data.author) + (data.year ? ', ' + data.year : '') : '') + '</div>';
    html += '<div class="taxon-path">Subfamily: <a onclick="selectTaxonById(TYPES.sf,' + data.subfamily_id + ')">' + esc(data.subfamily) + '</a></div>';
    html += '<dl class="info-grid">';
    html += '<dt>Genera</dt><dd>' + data.genera.length + '</dd>';
    html += '<dt>Species</dt><dd>' + esc(data.total_species) + '</dd>';
    html += '</dl>';
    if (data.genera && data.genera.length) {
      html += '<div class="detail-section"><h3>Genera</h3><div class="species-list">';
      data.genera.forEach(g => {
        html += '<div class="genus-item" onclick="selectTaxonById(TYPES.g,' + g.id + ')">'
          + '<em>' + esc(g.name) + '</em>'
          + ' <span style="color:#999;font-size:11px">' + g.species_count + ' spp</span></div>';
      });
      html += '</div></div>';
    }

  } else if (t === 'genus') {
    html += '<div class="detail-title"><em>' + esc(data.name) + '</em>';
    if (data.author) html += ' <span style="font-size:14px;font-weight:normal">' + esc(data.author) + (data.year ? ', ' + data.year : '') + '</span>';
    html += '</div>';
    let path = '';
    if (data.subfamily_id) path += '<a onclick="selectTaxonById(TYPES.sf,' + data.subfamily_id + ')">' + esc(data.subfamily) + '</a>';
    if (data.tribe) path += ' › <a onclick="selectTaxonById(TYPES.tr,' + data.tribe_id + ')">' + esc(data.tribe) + '</a>';
    html += '<div class="taxon-path">' + path + '</div>';
    if (data.type_species) {
      html += '<dl class="info-grid"><dt>Type species</dt><dd><em>' + esc(data.type_species) + '</em></dd></dl>';
    }
    if (data.synonyms && data.synonyms.length) {
      html += '<div class="detail-section"><h3>Genus Synonyms</h3><ul>';
      data.synonyms.forEach(s => { html += '<li><em>' + esc(s.synonym_name) + '</em>' + (s.author ? ' ' + esc(s.author) : '') + (s.year ? ', ' + s.year : '') + '</li>'; });
      html += '</ul></div>';
    }
    html += '<div class="detail-section"><h3>Species (' + data.species_count + ')</h3>';
    html += '<div class="species-list">';
    (data.species || []).forEach(sp => {
      html += '<div class="species-item" onclick="selectTaxonById(TYPES.sp,' + sp.id + ')">'
        + '<em>' + esc(data.name) + ' ' + esc(sp.epithet) + '</em>'
        + (sp.author ? ' <span style="color:#999;font-size:11px">' + esc(sp.author) + (sp.year ? ', ' + sp.year : '') + '</span>' : '')
        + (sp.status && sp.status !== 'valid' ? ' <span class="status-badge status-synonym">' + esc(sp.status) + '</span>' : '')
        + '</div>';
    });
    html += '</div></div>';

  } else if (t === 'species') {
    const badge = data.status === 'valid'
      ? '<span class="status-badge status-valid">valid</span>'
      : '<span class="status-badge status-synonym">' + esc(data.status) + '</span>';
    html += '<div class="detail-title">';
    html += formatSpeciesName(data.genus, data.epithet, data.author, data.year, data.original_genus);
    html += ' ' + badge + '</div>';
    let path = '';
    if (data.subfamily_id) path += '<a onclick="selectTaxonById(TYPES.sf,' + data.subfamily_id + ')">' + esc(data.subfamily) + '</a>';
    if (data.tribe) path += ' › <a onclick="selectTaxonById(TYPES.tr,' + data.tribe_id + ')">' + esc(data.tribe) + '</a>';
    if (data.genus_id) path += ' › <a onclick="selectTaxonById(TYPES.g,' + data.genus_id + ')">' + esc(data.genus) + '</a>';
    html += '<div class="taxon-path">' + path + '</div>';

    if (data.synonyms && data.synonyms.length) {
      html += '<div class="detail-section"><h3>Synonyms (' + data.synonyms.length + ')</h3><ul>';
      data.synonyms.forEach(s => {
        html += '<li><em>' + esc(s.original_genus || data.genus) + ' ' + esc(s.synonym_epithet) + '</em>';
        if (s.author) html += ' ' + esc(s.author);
        if (s.year) html += ', ' + s.year;
        html += '</li>';
      });
      html += '</ul></div>';
    }
    if (data.subspecies && data.subspecies.length) {
      html += '<div class="detail-section"><h3>Subspecies (' + data.subspecies.length + ')</h3><ul>';
      data.subspecies.forEach(ss => {
        html += '<li><em>' + esc(data.genus) + ' ' + esc(data.epithet) + ' ' + esc(ss.epithet) + '</em>';
        if (ss.author) html += ' ' + esc(ss.author);
        if (ss.year) html += ', ' + ss.year;
        html += '</li>';
      });
      html += '</ul></div>';
    }
    if (data.distribution && data.distribution.length) {
      html += '<div class="detail-section"><h3>Distribution (' + data.distribution.length + ' regions)</h3>';
      html += '<ul class="dist-list">';
      data.distribution.forEach(r => { html += '<li>' + esc(r) + '</li>'; });
      html += '</ul></div>';
    }
    if (data.hosts && data.hosts.length) {
      html += '<div class="detail-section"><h3>Host Records (' + data.hosts.length + ')</h3>';
      html += '<table class="host-table"><thead><tr><th>Family</th><th>Genus</th><th>Species</th><th>Plant host?</th></tr></thead><tbody>';
      data.hosts.forEach(h => {
        html += '<tr><td>' + esc(h.family) + '</td><td><em>' + esc(h.genus) + '</em></td><td><em>' + esc(h.species) + '</em></td><td>' + (h.plant_host ? 'Yes' : '') + '</td></tr>';
      });
      html += '</tbody></table></div>';
    }
  }

  panel.innerHTML = html || '<div class="empty-detail">No data found.</div>';
}

function selectTaxonById(type, id) {
  selectTaxon(type, id, null);
}

// ── search ────────────────────────────────────────────────────────────────────
let searchTimer = null;
let inSearchMode = false;

document.getElementById('tree-search').addEventListener('input', function() {
  clearTimeout(searchTimer);
  const q = this.value.trim();
  if (!q) {
    clearSearch();
    return;
  }
  searchTimer = setTimeout(() => doSearch(q), 400);
});

function doSearch(q) {
  inSearchMode = true;
  const container = document.getElementById('tree-container');
  container.innerHTML = '<div style="color:#aaa;padding:8px;font-size:12px">Searching…</div>';
  fetch('/api/browse/search?q=' + encodeURIComponent(q))
    .then(r => r.json())
    .then(data => renderSearchResults(data));
}

function clearSearch() {
  inSearchMode = false;
  const container = document.getElementById('tree-container');
  container.innerHTML = '<ul class="tree-list" id="tree-root"></ul>';
  selectedRow = null;
  initTree();
}

function renderSearchResults(data) {
  const container = document.getElementById('tree-container');
  let html = '';
  const total = (data.subfamilies||[]).length + (data.genera||[]).length + (data.species||[]).length;
  if (!total) { container.innerHTML = '<div style="color:#aaa;padding:8px;font-size:13px">No results found.</div>'; return; }

  if (data.subfamilies && data.subfamilies.length) {
    html += '<div class="search-section"><div class="search-section-title">Subfamilies</div>';
    data.subfamilies.forEach(sf => {
      html += '<div class="search-hit" onclick="selectTaxonById(TYPES.sf,' + sf.id + ')">'
        + '<strong>' + esc(sf.name) + '</strong></div>';
    });
    html += '</div>';
  }
  if (data.genera && data.genera.length) {
    html += '<div class="search-section"><div class="search-section-title">Genera</div>';
    data.genera.forEach(g => {
      html += '<div class="search-hit" onclick="selectTaxonById(TYPES.g,' + g.id + ')">'
        + '<em>' + esc(g.name) + '</em>'
        + ' <span class="search-hit-context">' + esc(g.subfamily) + (g.tribe ? ' › ' + esc(g.tribe) : '') + ' · ' + g.species_count + ' spp</span></div>';
    });
    html += '</div>';
  }
  if (data.species && data.species.length) {
    html += '<div class="search-section"><div class="search-section-title">Species</div>';
    data.species.forEach(sp => {
      html += '<div class="search-hit" onclick="selectTaxonById(TYPES.sp,' + sp.id + ')">'
        + '<em>' + esc(sp.genus) + ' ' + esc(sp.epithet) + '</em>'
        + (sp.author ? ' <span style="font-size:11px;color:#aaa">' + esc(sp.author) + (sp.year ? ', ' + sp.year : '') + '</span>' : '')
        + '<br><span class="search-hit-context">' + esc(sp.subfamily) + '</span></div>';
    });
    html += '</div>';
  }
  container.innerHTML = html;
}

// ── boot ──────────────────────────────────────────────────────────────────────
initTree();

</script>
""")

ADD_GENUS_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Add New Genus</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <form method="post">
        <label>Genus Name</label>
        <input type="text" name="name" required pattern="[A-Z][a-z]+" placeholder="Capitojoppa">

        <label>Subgenus (optional)</label>
        <input type="text" name="subgenus" pattern="[A-Z][a-z]*" placeholder="Leave blank if none">

        <label>Author(s)</label>
        <input type="text" name="author" required placeholder="Claridge, Kaunisto & Sääksjärvi">

        <label>Year</label>
        <input type="number" name="year" required min="1700" max="2100">

        <label>Subfamily</label>
        <select name="subfamily_id" id="subfamily_id" onchange="filterTribes()">
            <option value="">-- Select subfamily --</option>
            {% for sf in subfamilies %}
            <option value="{{ sf.id }}">{{ sf.name }}</option>
            {% endfor %}
        </select>

        <label>Tribe</label>
        <select name="tribe_id" id="tribe_id">
            <option value="">-- Unknown/Select tribe --</option>
            {% for t in tribes %}
            <option value="{{ t.id }}" data-subfamily="{{ t.subfamily_id or '' }}">{{ t.name }}</option>
            {% endfor %}
        </select>

        <script>
        function filterTribes() {
            const sfId = document.getElementById('subfamily_id').value;
            const tribeSelect = document.getElementById('tribe_id');
            const options = tribeSelect.querySelectorAll('option[data-subfamily]');
            options.forEach(opt => {
                opt.style.display = (!sfId || opt.dataset.subfamily === sfId) ? '' : 'none';
            });
            tribeSelect.value = '';
        }
        </script>

        <label>Source</label>
        <select name="source_key" required>
            <option value="">-- Select source --</option>
            {% for s in sources %}
            <option value="{{ s.citation_key }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
            {% endfor %}
        </select>

        <button type="submit">Add Genus</button>
    </form>
</div>
""")

ADD_SOURCE_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Add Literature Source</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <h2>Search Zotero</h2>
    <p style="color:#666">Make sure Zotero desktop is running to use this feature.</p>
    <div class="inline-form">
        <div><input type="text" id="zotero-query" placeholder="Search your Zotero library..."></div>
        <button type="button" onclick="searchZotero()">Search</button>
    </div>
    <div id="zotero-results" class="zotero-results"></div>
</div>

<div class="card">
    <h2>Manual Entry</h2>
    <form method="post">
        <label>Authors</label>
        <input type="text" name="authors" id="authors" required placeholder="Heinrich, G. H."
               oninput="updateCitationKey()">

        <label>Year</label>
        <input type="number" name="year" id="year" required min="1700" max="2100"
               oninput="updateCitationKey()">

        <label>Citation Key <span style="color:#666">(auto-generated, add a/b/c suffix for multiple papers same year)</span></label>
        <input type="text" name="citation_key" id="citation_key" required
               pattern="[A-Za-z]+[0-9]{4}[a-z]?" title="Format: AuthorYear or AuthorYeara">

        <label>Title</label>
        <input type="text" name="title" id="title" required>

        <label>Journal / Book title</label>
        <input type="text" name="journal" id="journal" placeholder="Zootaxa">

        <label>Volume</label>
        <input type="text" name="volume" id="volume" placeholder="4567">

        <label>Pages</label>
        <input type="text" name="pages" id="pages" placeholder="1–45">

        <label>DOI</label>
        <input type="text" name="doi" id="doi" placeholder="10.xxxx/xxxxx">

        <label>Notes / Abstract</label>
        <textarea name="notes" id="notes" rows="3"></textarea>

        <button type="submit">Add Source</button>
    </form>
</div>

<script>
function updateCitationKey() {
    const authors = document.getElementById('authors').value;
    const year = document.getElementById('year').value;
    const keyField = document.getElementById('citation_key');

    if (authors && year && year.length === 4) {
        // Extract first author's surname (before comma or space)
        let surname = authors.split(',')[0].split(' ')[0].trim();
        // Remove any non-alpha characters
        surname = surname.replace(/[^a-zA-Z]/g, '');
        // Capitalize first letter
        surname = surname.charAt(0).toUpperCase() + surname.slice(1).toLowerCase();
        keyField.value = surname + year;
    }
}
</script>

<script>
function searchZotero() {
    const query = document.getElementById('zotero-query').value;
    const resultsDiv = document.getElementById('zotero-results');
    resultsDiv.innerHTML = 'Searching...';

    fetch('/api/zotero-search?q=' + encodeURIComponent(query))
        .then(r => r.json())
        .then(data => {
            if (data.error) {
                resultsDiv.innerHTML = '<p style="color:#666">' + data.error + '</p>';
                return;
            }
            if (data.length === 0) {
                resultsDiv.innerHTML = '<p>No results found.</p>';
                return;
            }
            resultsDiv.innerHTML = data.map(item => `
                <div class="zotero-item" onclick="selectZotero(this)"
                     data-key="${item.citation_key}"
                     data-authors="${item.authors}"
                     data-year="${item.year}"
                     data-title="${item.title.replace(/"/g, '&quot;')}"
                     data-journal="${(item.journal || '').replace(/"/g, '&quot;')}"
                     data-volume="${(item.volume || '').replace(/"/g, '&quot;')}"
                     data-pages="${(item.pages || '').replace(/"/g, '&quot;')}"
                     data-doi="${(item.doi || '').replace(/"/g, '&quot;')}"
                     data-abstract="${(item.abstract || '').replace(/"/g, '&quot;')}">
                    <div class="title">${item.title}</div>
                    <div class="meta">${item.authors}, ${item.year}${item.journal ? ' — ' + item.journal : ''}${item.volume ? ' ' + item.volume : ''}${item.pages ? ':' + item.pages : ''}</div>
                    ${item.doi ? '<div class="meta" style="font-size:11px">DOI: ' + item.doi + '</div>' : ''}
                    ${item.abstract ? '<div class="abstract">' + item.abstract.substring(0, 200) + '...</div>' : ''}
                </div>
            `).join('');
        })
        .catch(err => {
            resultsDiv.innerHTML = '<p style="color:red">Error connecting to Zotero. Is it running?</p>';
        });
}

function selectZotero(el) {
    document.getElementById('citation_key').value = el.dataset.key;
    document.getElementById('authors').value = el.dataset.authors;
    document.getElementById('year').value = el.dataset.year;
    document.getElementById('title').value = el.dataset.title;
    document.getElementById('journal').value = el.dataset.journal || '';
    document.getElementById('volume').value = el.dataset.volume || '';
    document.getElementById('pages').value = el.dataset.pages || '';
    document.getElementById('doi').value = el.dataset.doi || '';
    document.getElementById('notes').value = el.dataset.abstract || '';

    // Scroll to form
    document.querySelector('form').scrollIntoView({ behavior: 'smooth' });
}

function deleteSource(id, key) {
    if (!confirm('Delete source "' + key + '"? This will fail if the source is used by any records.')) return;
    fetch('/api/admin/delete-source', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({id: id})
    })
    .then(r => r.json())
    .then(data => {
        if (data.error) {
            alert(data.error);
        } else {
            document.getElementById('source-row-' + id).remove();
        }
    })
    .catch(e => alert(e.message));
}
</script>

<div class="card">
    <h2>All Sources</h2>
    <table style="width:100%; border-collapse:collapse;">
        <thead>
            <tr>
                <th style="text-align:left; padding:6px; border-bottom:1px solid #ccc;">Key</th>
                <th style="text-align:left; padding:6px; border-bottom:1px solid #ccc;">Authors, Year</th>
                <th style="text-align:left; padding:6px; border-bottom:1px solid #ccc;">Title</th>
                <th style="text-align:right; padding:6px; border-bottom:1px solid #ccc;">Used by</th>
                <th style="padding:6px; border-bottom:1px solid #ccc;"></th>
            </tr>
        </thead>
        <tbody>
            {% for s in all_sources %}
            <tr id="source-row-{{ s.id }}">
                <td style="padding:6px; font-family:monospace;">{{ s.citation_key }}</td>
                <td style="padding:6px; white-space:nowrap;">{{ s.authors }}, {{ s.year }}</td>
                <td style="padding:6px; color:#444;">{{ s.title or '' }}</td>
                <td style="padding:6px; text-align:right;">{{ s.usage_count }}</td>
                <td style="padding:6px;">
                    {% if s.usage_count == 0 %}
                    <button onclick="deleteSource({{ s.id }}, '{{ s.citation_key }}')"
                            style="background:#dc3545; color:white; border:none; padding:3px 10px; cursor:pointer; border-radius:3px;">
                        Delete
                    </button>
                    {% else %}
                    <span style="color:#999; font-size:12px;">in use</span>
                    {% endif %}
                </td>
            </tr>
            {% endfor %}
        </tbody>
    </table>
</div>
""")

ADD_SPECIES_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Add New Species</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <form method="post">
        <label>Genus</label>
        <input type="text" name="genus" id="genus" list="genera-list" required placeholder="Start typing...">
        <datalist id="genera-list">
            {% for g in genera %}
            <option value="{{ g }}">
            {% endfor %}
        </datalist>

        <label>Species Epithet (lowercase)</label>
        <input type="text" name="epithet" required pattern="[a-z]+" placeholder="rubricauda">

        <label>Author</label>
        <input type="text" name="author" required placeholder="Claridge">

        <label>Year</label>
        <input type="number" name="year" required min="1700" max="2100">

        <label>Source</label>
        <select name="source_key" required>
            <option value="">-- Select source --</option>
            {% for s in sources %}
            <option value="{{ s.citation_key }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
            {% endfor %}
        </select>

        <label>Original Genus (if different, optional)</label>
        <input type="text" name="original_genus" placeholder="Leave blank if described in current genus">

        <button type="submit">Add Species</button>
    </form>
</div>
""")

ADD_SYNONYM_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Add Species Synonym</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <form method="post">
        <h3>Valid Species (the accepted name)</h3>
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
            <div>
                <label>Genus</label>
                <input type="text" name="genus" list="genera-list" required>
                <datalist id="genera-list">
                    {% for g in genera %}
                    <option value="{{ g }}">
                    {% endfor %}
                </datalist>
            </div>
            <div>
                <label>Epithet</label>
                <input type="text" name="epithet" required>
            </div>
        </div>

        <h3 style="margin-top: 20px;">Synonym Details</h3>
        <label>Synonym Epithet</label>
        <input type="text" name="syn_epithet" required pattern="[a-z]+">

        <label>Synonym Author</label>
        <input type="text" name="syn_author" required>

        <label>Synonym Year</label>
        <input type="number" name="syn_year" required min="1700" max="2100">

        <label>Original Genus of Synonym</label>
        <input type="text" name="original_genus" placeholder="e.g., Ichneumon">

        <label>Source</label>
        <select name="source_key" required>
            <option value="">-- Select source --</option>
            {% for s in sources %}
            <option value="{{ s.citation_key }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
            {% endfor %}
        </select>

        <button type="submit">Add Synonym</button>
    </form>
</div>
""")

ADD_DISTRIBUTION_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Add Distribution Record</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <form method="post">
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
            <div>
                <label>Genus</label>
                <input type="text" name="genus" list="genera-list" required>
                <datalist id="genera-list">
                    {% for g in genera %}
                    <option value="{{ g }}">
                    {% endfor %}
                </datalist>
            </div>
            <div>
                <label>Epithet</label>
                <input type="text" name="epithet" required>
            </div>
        </div>

        <label>Region</label>
        <input type="text" name="region" list="regions-list" required placeholder="e.g., Mexico, California, Ontario">
        <datalist id="regions-list">
            {% for r in regions %}
            <option value="{{ r }}">
            {% endfor %}
        </datalist>

        <label>Source</label>
        <select name="source_key" required>
            <option value="">-- Select source --</option>
            {% for s in sources %}
            <option value="{{ s.citation_key }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
            {% endfor %}
        </select>

        <button type="submit">Add Distribution</button>
    </form>
</div>
""")

ADD_HOST_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Add Host Record</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <h2>Parasitoid Species</h2>
    <form method="post">
        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
            <div>
                <label>Parasitoid Genus</label>
                <input type="text" name="para_genus" list="genera-list" required placeholder="e.g., Coelichneumon">
                <datalist id="genera-list">
                    {% for g in genera %}
                    <option value="{{ g }}">
                    {% endfor %}
                </datalist>
            </div>
            <div>
                <label>Parasitoid Epithet</label>
                <input type="text" name="para_epithet" required placeholder="e.g., validus">
            </div>
        </div>

        <h2 style="margin-top: 25px;">Host Information</h2>

        <label>Host Family</label>
        <input type="text" name="host_family" list="families-list" required placeholder="e.g., Noctuidae, Geometridae">
        <datalist id="families-list">
            {% for f in families %}
            <option value="{{ f }}">
            {% endfor %}
        </datalist>

        <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
            <div>
                <label>Host Genus (optional)</label>
                <input type="text" name="host_genus" placeholder="e.g., Agrotis">
            </div>
            <div>
                <label>Host Species (optional)</label>
                <input type="text" name="host_species" placeholder="e.g., ipsilon">
            </div>
        </div>

        <label>Plant Host (optional - what the host feeds on)</label>
        <input type="text" name="plant_host" placeholder="e.g., Zea mays, Quercus">

        <label>Source</label>
        <select name="source_key" required>
            <option value="">-- Select source --</option>
            {% for s in sources %}
            <option value="{{ s.citation_key }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
            {% endfor %}
        </select>

        <button type="submit">Add Host Record</button>
    </form>
</div>

<div class="card">
    <h2>Recent Host Records</h2>
    <table style="width:100%; font-size: 14px;">
        <tr style="background: #f0f0f0;"><th>Parasitoid</th><th>Host</th><th>Plant</th></tr>
        {% for h in recent_hosts %}
        <tr style="border-bottom: 1px solid #eee;">
            <td><em>{{ h.para_genus }} {{ h.para_epithet }}</em></td>
            <td>{{ h.host_family }}: <em>{{ h.host_genus or '' }} {{ h.host_species or '' }}</em></td>
            <td>{{ h.plant_host or '-' }}</td>
        </tr>
        {% endfor %}
        {% if not recent_hosts %}<tr><td colspan="3">No host records yet.</td></tr>{% endif %}
    </table>
</div>
""")

BATCH_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Batch Import</h1>

<div class="card">
    <h2>Paste Structured Data</h2>
    <p>Paste JSON output from a chatbot or use the format below. This allows bulk import of taxonomic changes from a paper.</p>

    <label>Source (required for all entries)</label>
    <select name="source_key" id="source_key">
        <option value="">-- Select source --</option>
        {% for s in sources %}
        <option value="{{ s.citation_key }}">{{ s.authors }}, {{ s.year }}{% if s.title %} — {{ s.title }}{% endif %}</option>
        {% endfor %}
    </select>

    <label>JSON Data</label>
    <textarea id="batch-json" rows="20" placeholder='{
  "new_genera": [
    {"name": "Capitojoppa", "author": "Claridge, Kaunisto & Sääksjärvi", "year": 2023, "tribe": "ICHNEUMONINI", "subfamily": "ICHNEUMONINAE"}
  ],
  "new_species": [
    {"genus": "Capitojoppa", "epithet": "amazonica", "author": "Claridge, Sääksjärvi & Kaunisto", "year": 2023}
  ],
  "new_synonyms": [
    {"genus": "Jethsura", "epithet": "pyriformis", "syn_epithet": "oldname", "syn_author": "Smith", "syn_year": 1900, "original_genus": "Ichneumon"}
  ],
  "distributions": [
    {"genus": "Capitojoppa", "epithet": "amazonica", "country": "Peru"},
    {"genus": "Capitojoppa", "epithet": "amazonica", "country": "United States", "state": "Florida"}
  ],
  "host_records": [
    {"genus": "Coelichneumon", "epithet": "validus", "host_family": "Noctuidae", "host_genus": "Agrotis", "host_species": "ipsilon"}
  ]
}'></textarea>

    <button type="button" onclick="previewBatch()">Preview</button>
    <button type="button" onclick="importBatch()" style="background: #28a745;">Import All</button>

    <div id="batch-preview"></div>
</div>

<div class="card">
    <h2>Example Format for Chatbots</h2>
    <p>Give this prompt to a chatbot along with a paper (full text or abstract):</p>
    <button type="button" onclick="copyPrompt()" style="margin-bottom: 10px;">Copy Prompt</button>
    <pre id="chatbot-prompt">Parse this taxonomic paper and output JSON with the following structure:
{
  "new_genera": [{"name": "...", "author": "...", "year": ..., "subfamily": "...", "tribe": "..."}],
  "new_species": [{"genus": "...", "epithet": "...", "author": "...", "year": ...}],
  "new_synonyms": [{"genus": "...", "epithet": "...", "syn_epithet": "...", "syn_author": "...", "syn_year": ..., "original_genus": "..."}],
  "distributions": [{"genus": "...", "epithet": "...", "country": "...", "state": "..."}],
  "host_records": [{"genus": "...", "epithet": "...", "host_family": "...", "host_genus": "...", "host_species": "..."}]
}

Rules:
- Only include entries explicitly stated in the paper. Do not infer ranges, hosts, or synonymies.
- Use lowercase for all species epithets.
- For new genera: name, author(s), year, subfamily (ALL CAPS), tribe (ALL CAPS if known).
- For distributions:
  - Derive ONLY from "Material examined" specimen data — not from range descriptions.
  - Always provide "country" as the full English country name (e.g. "United States", "Russia", "United Kingdom").
  - Add "state" only when the paper explicitly names a state, province, or territory. Use the full name
    (e.g. "California", "Ontario", "Bavaria", "Primorsky Krai", "New South Wales", "Jalisco").
  - Omit "state" entirely for country-level records — do not set it to null or empty.
  - Create a SEPARATE entry for each distinct country/state combination.
  - Zoogeographic terms ("Neotropical", "Palearctic", "Afrotropical") are NOT valid distribution entries.
  - Do not assume endemism; capture every locality mentioned in specimen data.
- For host records: host_family required; host_genus and host_species only if explicitly stated.
- Include empty arrays [] for categories with no entries.

IMPORTANT: Scan the "Material examined" section once per species to ensure all localities are captured.</pre>
</div>

<script>
function copyPrompt() {
    const prompt = document.getElementById('chatbot-prompt').innerText;
    navigator.clipboard.writeText(prompt).then(() => {
        event.target.textContent = 'Copied!';
        setTimeout(() => { event.target.textContent = 'Copy Prompt'; }, 2000);
    });
}

function previewBatch() {
    const json = document.getElementById('batch-json').value;
    const source = document.getElementById('source_key').value;
    const preview = document.getElementById('batch-preview');

    try {
        const data = JSON.parse(json);
        let html = '<h3>Preview:</h3>';

        if (data.new_genera) {
            html += '<h4>New Genera (' + data.new_genera.length + ')</h4>';
            data.new_genera.forEach(g => {
                html += '<div class="batch-item"><strong>' + g.name + '</strong> ' + g.author + ', ' + g.year + '</div>';
            });
        }

        if (data.new_species) {
            html += '<h4>New Species (' + data.new_species.length + ')</h4>';
            data.new_species.forEach(sp => {
                html += '<div class="batch-item">' + sp.genus + ' ' + sp.epithet + ' ' + sp.author + ', ' + sp.year + '</div>';
            });
        }

        if (data.new_synonyms) {
            html += '<h4>New Synonyms (' + data.new_synonyms.length + ')</h4>';
            data.new_synonyms.forEach(syn => {
                html += '<div class="batch-item">' + syn.syn_epithet + ' = ' + syn.genus + ' ' + syn.epithet + '</div>';
            });
        }

        if (data.distributions) {
            html += '<h4>Distributions (' + data.distributions.length + ')</h4>';
            data.distributions.forEach(d => {
                const loc = d.country ? (d.state ? d.country + ': ' + d.state : d.country) : (d.region || '?');
                html += '<div class="batch-item">' + d.genus + ' ' + d.epithet + ' — ' + loc + '</div>';
            });
        }

        if (data.host_records) {
            html += '<h4>Host Records (' + data.host_records.length + ')</h4>';
            data.host_records.forEach(h => {
                const host = (h.host_genus || '') + ' ' + (h.host_species || '') || h.host_family;
                html += '<div class="batch-item">' + h.genus + ' ' + h.epithet + ' reared from ' + h.host_family + ': ' + host.trim() + '</div>';
            });
        }

        preview.innerHTML = html;
    } catch (e) {
        preview.innerHTML = '<div class="error">Invalid JSON: ' + e.message + '</div>';
    }
}

function importBatch() {
    const json = document.getElementById('batch-json').value;
    const source = document.getElementById('source_key').value;

    if (!source) {
        alert('Please select a source first');
        return;
    }

    fetch('/api/batch-import', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({source_key: source, data: JSON.parse(json)})
    })
    .then(r => r.json())
    .then(result => {
        const preview = document.getElementById('batch-preview');
        let html = '';
        if (result.success) {
            html = '<div class="success">' + result.message + '</div>';
        } else {
            html = '<div class="error">' + result.error + '</div>';
        }
        if (result.skipped && result.skipped.length > 0) {
            html += '<div class="error" style="margin-top:10px"><strong>Skipped items:</strong><ul style="margin:5px 0">';
            result.skipped.forEach(s => {
                html += '<li>' + s + '</li>';
            });
            html += '</ul></div>';
        }
        preview.innerHTML = html;
    });
}
</script>
""")

SEARCH_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Search Results: "{{ query }}"</h1>

<div class="card">
    <h2>Genera ({{ genera | length }})</h2>
    {% for g in genera %}
    <div style="padding: 5px 0; border-bottom: 1px solid #eee;">
        <strong>{{ g.name }}</strong>{% if g.subgenus %} ({{ g.subgenus }}){% endif %}
        {{ g.author }}, {{ g.year }} - {{ g.subfamily }}: {{ g.tribe }}
    </div>
    {% endfor %}
    {% if not genera %}<p>No genera found.</p>{% endif %}
</div>

<div class="card">
    <h2>Species ({{ species | length }})</h2>
    {% for s in species %}
    <div style="padding: 5px 0; border-bottom: 1px solid #eee;">
        <strong>{{ s.genus }} {{ s.epithet }}</strong> {{ s.author }}, {{ s.year }}
        {% if s.original_genus %}<span style="color:#666">(from {{ s.original_genus }})</span>{% endif %}
    </div>
    {% endfor %}
    {% if not species %}<p>No species found.</p>{% endif %}
</div>
""")

EXPLORE_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Explore Species</h1>

<div class="card">
    <div style="margin-bottom: 10px;">
        <label for="q">Search (genus, species, or synonym names)</label>
        <input type="text" id="q" placeholder="Type to search..." oninput="triggerSearch()">
    </div>
    <div style="display: grid; grid-template-columns: 1fr 1fr 1fr 1fr; gap: 10px; margin-bottom: 10px;">
        <div>
            <label for="subfamily_id">Subfamily</label>
            <select id="subfamily_id" onchange="filterTribes(); triggerSearchNow()">
                <option value="">All</option>
                {% for sf in subfamilies %}
                <option value="{{ sf.id }}">{{ sf.name }}</option>
                {% endfor %}
            </select>
        </div>
        <div>
            <label for="tribe_id">Tribe</label>
            <select id="tribe_id" onchange="triggerSearchNow()">
                <option value="">All</option>
                {% for t in tribes %}
                <option value="{{ t.id }}" data-sf="{{ t.subfamily_id }}">{{ t.name }}</option>
                {% endfor %}
            </select>
        </div>
        <div>
            <label for="genus">Genus</label>
            <input type="text" id="genus" placeholder="Genus name..." oninput="triggerSearch()">
        </div>
        <div>
            <label for="species">Species epithet</label>
            <input type="text" id="species" placeholder="Epithet..." oninput="triggerSearch()">
        </div>
    </div>
    <div style="display: grid; grid-template-columns: 1fr 1fr 1fr 1fr; gap: 10px;">
        <div>
            <label for="region_id">Region</label>
            <select id="region_id" onchange="triggerSearchNow()">
                <option value="">All</option>
                {% for r in regions %}
                <option value="{{ r.id }}">{{ r.name }}</option>
                {% endfor %}
            </select>
        </div>
        <div>
            <label for="host">Host taxon</label>
            <input type="text" id="host" placeholder="Host family/genus/species..." oninput="triggerSearch()">
        </div>
        <div>
            <label for="status">Status</label>
            <select id="status" onchange="triggerSearchNow()">
                <option value="">All</option>
                <option value="valid">Valid</option>
                <option value="synonym">Synonym</option>
                <option value="homonym">Homonym</option>
                <option value="uncertain">Uncertain</option>
            </select>
        </div>
        <div style="display: flex; align-items: end;">
            <button onclick="clearFilters()" style="margin-top: 0; background: #666;">Clear Filters</button>
        </div>
    </div>
</div>

<div class="card">
    <div id="status-line" style="color: #666; margin-bottom: 10px;">Loading...</div>
    <table style="width: 100%; border-collapse: collapse;">
        <thead>
            <tr style="border-bottom: 2px solid #3d7344; text-align: left;">
                <th style="padding: 8px;">Subfamily</th>
                <th style="padding: 8px;">Tribe</th>
                <th style="padding: 8px;">Genus</th>
                <th style="padding: 8px;">Species</th>
                <th style="padding: 8px;">Author</th>
                <th style="padding: 8px;">Year</th>
                <th style="padding: 8px;">Status</th>
            </tr>
        </thead>
        <tbody id="results-body">
        </tbody>
    </table>
    <div id="pagination" style="display: flex; justify-content: center; align-items: center; gap: 15px; margin-top: 15px;">
    </div>
</div>

<script>
let searchTimer = null;
let currentPage = 1;
const allTribes = document.querySelectorAll('#tribe_id option[data-sf]');

function triggerSearch() {
    clearTimeout(searchTimer);
    searchTimer = setTimeout(doSearch, 400);
}

function triggerSearchNow() {
    clearTimeout(searchTimer);
    currentPage = 1;
    doSearch();
}

function doSearch() {
    currentPage = Math.max(1, currentPage);
    const params = new URLSearchParams();
    const fields = ['q', 'subfamily_id', 'tribe_id', 'genus', 'species', 'region_id', 'host', 'status'];
    fields.forEach(f => {
        const val = document.getElementById(f).value.trim();
        if (val) params.set(f, val);
    });
    params.set('page', currentPage);

    fetch('/api/explore?' + params.toString())
        .then(r => r.json())
        .then(renderResults)
        .catch(err => {
            document.getElementById('status-line').textContent = 'Error: ' + err.message;
        });
}

function renderResults(data) {
    const start = (data.page - 1) * data.per_page + 1;
    const end = Math.min(data.page * data.per_page, data.total);
    document.getElementById('status-line').textContent = data.total === 0
        ? 'No species found'
        : 'Showing ' + start + '\\u2013' + end + ' of ' + data.total.toLocaleString() + ' species';

    const tbody = document.getElementById('results-body');
    tbody.innerHTML = '';
    data.results.forEach(r => {
        const tr = document.createElement('tr');
        tr.style.borderBottom = '1px solid #eee';
        tr.style.cursor = 'default';
        tr.onmouseenter = () => tr.style.background = '#f0f8f0';
        tr.onmouseleave = () => tr.style.background = '';
        tr.innerHTML = '<td style="padding:6px 8px">' + esc(r.subfamily || '') + '</td>'
            + '<td style="padding:6px 8px">' + esc(r.tribe || '') + '</td>'
            + '<td style="padding:6px 8px"><i>' + esc(r.genus) + '</i></td>'
            + '<td style="padding:6px 8px"><i>' + esc(r.epithet) + '</i></td>'
            + '<td style="padding:6px 8px">' + esc(r.author || '') + '</td>'
            + '<td style="padding:6px 8px">' + (r.year || '') + '</td>'
            + '<td style="padding:6px 8px">' + esc(r.status || '') + '</td>';
        tbody.appendChild(tr);
    });

    const pag = document.getElementById('pagination');
    if (data.pages <= 1) { pag.innerHTML = ''; return; }
    pag.innerHTML = '<button onclick="goPage(' + (data.page - 1) + ')"' + (data.page <= 1 ? ' disabled' : '') + ' style="margin:0">Prev</button>'
        + '<span>Page ' + data.page + ' of ' + data.pages + '</span>'
        + '<button onclick="goPage(' + (data.page + 1) + ')"' + (data.page >= data.pages ? ' disabled' : '') + ' style="margin:0">Next</button>';
}

function esc(s) {
    const d = document.createElement('div');
    d.textContent = s;
    return d.innerHTML;
}

function filterTribes() {
    const sfId = document.getElementById('subfamily_id').value;
    const tribeSelect = document.getElementById('tribe_id');
    tribeSelect.value = '';
    allTribes.forEach(opt => {
        opt.style.display = (!sfId || opt.dataset.sf === sfId) ? '' : 'none';
    });
}

function clearFilters() {
    ['q', 'genus', 'species', 'host'].forEach(f => document.getElementById(f).value = '');
    ['subfamily_id', 'tribe_id', 'region_id', 'status'].forEach(f => document.getElementById(f).value = '');
    filterTribes();
    currentPage = 1;
    doSearch();
}

function goPage(n) {
    currentPage = n;
    doSearch();
}

// Initial load
doSearch();
</script>
""")

RECLASSIFY_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Taxonomic Reclassification</h1>

{% if message %}
<div class="{{ 'success' if success else 'error' }}">{{ message }}</div>
{% endif %}

<div class="card">
    <label>Operation Type</label>
    <select id="op-type" onchange="showOperation()">
        <option value="">-- Select operation --</option>
        <option value="move_genus">Move Genus (to different tribe/subfamily)</option>
        <option value="move_species">Move Species (to different genus)</option>
        <option value="promote_tribe">Promote Tribe to Subfamily</option>
        <option value="demote_subfamily">Demote Subfamily to Tribe</option>
        <option value="merge_tribes">Merge Tribes</option>
    </select>

    <div style="margin-top: 10px;">
        <label><input type="checkbox" id="is-correction"> This is a Taxapad correction (not a new taxonomic act)</label>
    </div>
</div>

<!-- Move Genus -->
<div class="card op-section" id="op-move_genus" style="display:none">
    <h2>Move Genus</h2>
    <label>Genus</label>
    <input type="text" id="mg-genus" list="genera-list" placeholder="Start typing..." onchange="lookupGenus()">
    <datalist id="genera-list">
        {% for g in genera %}
        <option value="{{ g.name }}" data-id="{{ g.id }}">
        {% endfor %}
    </datalist>
    <div id="mg-current" style="padding: 10px; margin: 10px 0; background: #f8f8f8; border-radius: 4px; display: none;">
        Current placement: <strong id="mg-current-text"></strong>
    </div>

    <label>New Subfamily</label>
    <select id="mg-subfamily" onchange="filterMgTribes()">
        <option value="">-- Select subfamily --</option>
        {% for sf in subfamilies %}
        <option value="{{ sf.id }}">{{ sf.name }}</option>
        {% endfor %}
    </select>

    <label>New Tribe</label>
    <select id="mg-tribe">
        <option value="">-- No tribe (tribeless placement) --</option>
        {% for t in tribes %}
        <option value="{{ t.id }}" data-subfamily="{{ t.subfamily_id or '' }}">{{ t.name }}</option>
        {% endfor %}
    </select>

    <label>Source</label>
    <select id="mg-source">
        <option value="">-- Select source --</option>
        {% for s in sources %}
        <option value="{{ s.id }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
        {% endfor %}
    </select>

    <label>Notes</label>
    <textarea id="mg-notes" rows="2" placeholder="Reason for reclassification..."></textarea>

    <button type="button" onclick="previewChange('move_genus')">Preview</button>
    <button type="button" onclick="executeChange('move_genus')" style="background: #28a745;">Apply Change</button>
    <div id="mg-preview" style="margin-top: 10px;"></div>
</div>

<!-- Move Species -->
<div class="card op-section" id="op-move_species" style="display:none">
    <h2>Move Species to Different Genus</h2>
    <div style="display: grid; grid-template-columns: 1fr 1fr; gap: 10px;">
        <div>
            <label>Current Genus</label>
            <input type="text" id="ms-genus" list="genera-list" placeholder="Start typing...">
        </div>
        <div>
            <label>Epithet</label>
            <input type="text" id="ms-epithet" placeholder="e.g., rubricauda">
        </div>
    </div>

    <label>New Genus</label>
    <input type="text" id="ms-new-genus" list="genera-list" placeholder="Start typing...">

    <label>Source</label>
    <select id="ms-source">
        <option value="">-- Select source --</option>
        {% for s in sources %}
        <option value="{{ s.id }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
        {% endfor %}
    </select>

    <label>Notes</label>
    <textarea id="ms-notes" rows="2" placeholder="Reason for transfer..."></textarea>

    <button type="button" onclick="executeChange('move_species')" style="background: #28a745;">Apply Change</button>
    <div id="ms-preview" style="margin-top: 10px;"></div>
</div>

<!-- Promote Tribe -->
<div class="card op-section" id="op-promote_tribe" style="display:none">
    <h2>Promote Tribe to Subfamily</h2>
    <label>Tribe to Promote</label>
    <select id="pt-tribe" onchange="previewPromote()">
        <option value="">-- Select tribe --</option>
        {% for t in tribes %}
        <option value="{{ t.id }}">{{ t.name }} (in {{ t.subfamily_name }})</option>
        {% endfor %}
    </select>

    <div id="pt-preview-info" style="padding: 10px; margin: 10px 0; background: #f8f8f8; border-radius: 4px; display: none;"></div>

    <label>New Subfamily Author</label>
    <input type="text" id="pt-author" placeholder="Author(s) of the new subfamily">

    <label>New Subfamily Year</label>
    <input type="number" id="pt-year" min="1700" max="2100">

    <label>Source</label>
    <select id="pt-source">
        <option value="">-- Select source --</option>
        {% for s in sources %}
        <option value="{{ s.id }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
        {% endfor %}
    </select>

    <label>Notes</label>
    <textarea id="pt-notes" rows="2" placeholder="Reason for promotion..."></textarea>

    <button type="button" onclick="executeChange('promote_tribe')" style="background: #28a745;">Apply Change</button>
    <div id="pt-result" style="margin-top: 10px;"></div>
</div>

<!-- Demote Subfamily -->
<div class="card op-section" id="op-demote_subfamily" style="display:none">
    <h2>Demote Subfamily to Tribe</h2>
    <label>Subfamily to Demote</label>
    <select id="ds-subfamily" onchange="previewDemote()">
        <option value="">-- Select subfamily --</option>
        {% for sf in subfamilies %}
        <option value="{{ sf.id }}">{{ sf.name }}</option>
        {% endfor %}
    </select>

    <div id="ds-preview-info" style="padding: 10px; margin: 10px 0; background: #f8f8f8; border-radius: 4px; display: none;"></div>

    <label>Target Subfamily (where the new tribe will go)</label>
    <select id="ds-target">
        <option value="">-- Select target subfamily --</option>
        {% for sf in subfamilies %}
        <option value="{{ sf.id }}">{{ sf.name }}</option>
        {% endfor %}
    </select>

    <label>New Tribe Author</label>
    <input type="text" id="ds-author" placeholder="Author(s)">

    <label>New Tribe Year</label>
    <input type="number" id="ds-year" min="1700" max="2100">

    <label>Source</label>
    <select id="ds-source">
        <option value="">-- Select source --</option>
        {% for s in sources %}
        <option value="{{ s.id }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
        {% endfor %}
    </select>

    <label>Notes</label>
    <textarea id="ds-notes" rows="2"></textarea>

    <button type="button" onclick="executeChange('demote_subfamily')" style="background: #28a745;">Apply Change</button>
    <div id="ds-result" style="margin-top: 10px;"></div>
</div>

<!-- Merge Tribes -->
<div class="card op-section" id="op-merge_tribes" style="display:none">
    <h2>Merge Tribes</h2>
    <label>Tribe to Absorb (will be deleted)</label>
    <select id="mt-source-tribe" onchange="previewMerge()">
        <option value="">-- Select tribe --</option>
        {% for t in tribes %}
        <option value="{{ t.id }}">{{ t.name }} (in {{ t.subfamily_name }})</option>
        {% endfor %}
    </select>

    <div id="mt-preview-info" style="padding: 10px; margin: 10px 0; background: #f8f8f8; border-radius: 4px; display: none;"></div>

    <label>Surviving Tribe (genera will move here)</label>
    <select id="mt-surviving-tribe">
        <option value="">-- Select tribe --</option>
        {% for t in tribes %}
        <option value="{{ t.id }}">{{ t.name }} (in {{ t.subfamily_name }})</option>
        {% endfor %}
    </select>

    <label>Source</label>
    <select id="mt-source">
        <option value="">-- Select source --</option>
        {% for s in sources %}
        <option value="{{ s.id }}">{{ s.citation_key }} - {{ s.authors }}, {{ s.year }}</option>
        {% endfor %}
    </select>

    <label>Notes</label>
    <textarea id="mt-notes" rows="2"></textarea>

    <button type="button" onclick="executeChange('merge_tribes')" style="background: #28a745;">Apply Change</button>
    <div id="mt-result" style="margin-top: 10px;"></div>
</div>

<!-- Change History -->
<div class="card">
    <h2>Recent Taxonomic Changes</h2>
    <table style="width:100%; font-size: 14px;">
        <tr style="background: #f0f0f0;">
            <th style="padding:5px">Date</th>
            <th style="padding:5px">Type</th>
            <th style="padding:5px">Taxon</th>
            <th style="padding:5px">Source</th>
            <th style="padding:5px">Notes</th>
        </tr>
        {% for c in changes %}
        <tr style="border-bottom: 1px solid #eee;">
            <td style="padding:5px; white-space:nowrap;">{{ c.applied_at[:10] }}</td>
            <td style="padding:5px;"><span style="background:#e8f5e9; padding:2px 6px; border-radius:3px; font-size:12px;">{{ c.change_type }}</span></td>
            <td style="padding:5px;"><strong>{{ c.taxon_name }}</strong> <span style="color:#666">({{ c.taxon_type }})</span></td>
            <td style="padding:5px;">{{ c.citation_key }}</td>
            <td style="padding:5px; color:#666;">{{ c.notes or '' }}</td>
        </tr>
        {% endfor %}
        {% if not changes %}<tr><td colspan="5" style="padding:10px; color:#666;">No taxonomic changes recorded yet.</td></tr>{% endif %}
    </table>
</div>

<script>
function showOperation() {
    document.querySelectorAll('.op-section').forEach(el => el.style.display = 'none');
    const op = document.getElementById('op-type').value;
    if (op) {
        document.getElementById('op-' + op).style.display = 'block';
    }
}

function filterMgTribes() {
    const sfId = document.getElementById('mg-subfamily').value;
    const tribeSelect = document.getElementById('mg-tribe');
    const options = tribeSelect.querySelectorAll('option[data-subfamily]');
    options.forEach(opt => {
        opt.style.display = (!sfId || opt.dataset.subfamily === sfId) ? '' : 'none';
    });
    tribeSelect.value = '';
}

function lookupGenus() {
    const name = document.getElementById('mg-genus').value;
    if (!name) return;
    fetch('/api/taxon-info?type=genus&name=' + encodeURIComponent(name))
        .then(r => r.json())
        .then(data => {
            if (data.error) return;
            const el = document.getElementById('mg-current');
            el.style.display = 'block';
            document.getElementById('mg-current-text').textContent =
                (data.subfamily || 'Unknown subfamily') + ' > ' + (data.tribe || 'No tribe') +
                ' (genus id: ' + data.id + ')';
            el.dataset.genusId = data.id;
        });
}

function previewPromote() {
    const tribeId = document.getElementById('pt-tribe').value;
    if (!tribeId) return;
    fetch('/api/reclassify-preview?op=promote_tribe&tribe_id=' + tribeId)
        .then(r => r.json())
        .then(data => {
            const el = document.getElementById('pt-preview-info');
            el.style.display = 'block';
            el.innerHTML = '<strong>' + data.genera_count + ' genera</strong> will be moved to the new subfamily:<br>' +
                data.genera_names.map(n => '<span style="margin-right:8px;">' + n + '</span>').join('');
        });
}

function previewDemote() {
    const sfId = document.getElementById('ds-subfamily').value;
    if (!sfId) return;
    fetch('/api/reclassify-preview?op=demote_subfamily&subfamily_id=' + sfId)
        .then(r => r.json())
        .then(data => {
            const el = document.getElementById('ds-preview-info');
            el.style.display = 'block';
            el.innerHTML = '<strong>' + data.genera_count + ' genera</strong> will be placed in the new tribe:<br>' +
                data.genera_names.map(n => '<span style="margin-right:8px;">' + n + '</span>').join('');
        });
}

function previewMerge() {
    const tribeId = document.getElementById('mt-source-tribe').value;
    if (!tribeId) return;
    fetch('/api/reclassify-preview?op=merge_tribes&tribe_id=' + tribeId)
        .then(r => r.json())
        .then(data => {
            const el = document.getElementById('mt-preview-info');
            el.style.display = 'block';
            el.innerHTML = '<strong>' + data.genera_count + ' genera</strong> will be moved:<br>' +
                data.genera_names.map(n => '<span style="margin-right:8px;">' + n + '</span>').join('');
        });
}

function executeChange(op) {
    const isCorrection = document.getElementById('is-correction').checked;
    let payload = {operation: op, is_correction: isCorrection};
    let resultDiv;

    if (op === 'move_genus') {
        const genusEl = document.getElementById('mg-current');
        payload.genus_id = parseInt(genusEl.dataset.genusId);
        payload.new_tribe_id = document.getElementById('mg-tribe').value || null;
        payload.new_subfamily_id = document.getElementById('mg-subfamily').value;
        payload.source_id = document.getElementById('mg-source').value;
        payload.notes = document.getElementById('mg-notes').value;
        resultDiv = document.getElementById('mg-preview');
        if (!payload.genus_id || !payload.new_subfamily_id || !payload.source_id) {
            resultDiv.innerHTML = '<div class="error">Please fill in genus, subfamily, and source.</div>';
            return;
        }
    } else if (op === 'move_species') {
        payload.genus = document.getElementById('ms-genus').value;
        payload.epithet = document.getElementById('ms-epithet').value;
        payload.new_genus = document.getElementById('ms-new-genus').value;
        payload.source_id = document.getElementById('ms-source').value;
        payload.notes = document.getElementById('ms-notes').value;
        resultDiv = document.getElementById('ms-preview');
        if (!payload.genus || !payload.epithet || !payload.new_genus || !payload.source_id) {
            resultDiv.innerHTML = '<div class="error">Please fill in all fields.</div>';
            return;
        }
    } else if (op === 'promote_tribe') {
        payload.tribe_id = document.getElementById('pt-tribe').value;
        payload.author = document.getElementById('pt-author').value;
        payload.year = document.getElementById('pt-year').value;
        payload.source_id = document.getElementById('pt-source').value;
        payload.notes = document.getElementById('pt-notes').value;
        resultDiv = document.getElementById('pt-result');
        if (!payload.tribe_id || !payload.author || !payload.year || !payload.source_id) {
            resultDiv.innerHTML = '<div class="error">Please fill in tribe, author, year, and source.</div>';
            return;
        }
    } else if (op === 'demote_subfamily') {
        payload.subfamily_id = document.getElementById('ds-subfamily').value;
        payload.target_subfamily_id = document.getElementById('ds-target').value;
        payload.author = document.getElementById('ds-author').value;
        payload.year = document.getElementById('ds-year').value;
        payload.source_id = document.getElementById('ds-source').value;
        payload.notes = document.getElementById('ds-notes').value;
        resultDiv = document.getElementById('ds-result');
        if (!payload.subfamily_id || !payload.target_subfamily_id || !payload.source_id) {
            resultDiv.innerHTML = '<div class="error">Please fill in all required fields.</div>';
            return;
        }
    } else if (op === 'merge_tribes') {
        payload.source_tribe_id = document.getElementById('mt-source-tribe').value;
        payload.surviving_tribe_id = document.getElementById('mt-surviving-tribe').value;
        payload.source_id = document.getElementById('mt-source').value;
        payload.notes = document.getElementById('mt-notes').value;
        resultDiv = document.getElementById('mt-result');
        if (!payload.source_tribe_id || !payload.surviving_tribe_id || !payload.source_id) {
            resultDiv.innerHTML = '<div class="error">Please fill in both tribes and source.</div>';
            return;
        }
    }

    if (payload.new_tribe_id) payload.new_tribe_id = parseInt(payload.new_tribe_id);
    if (payload.new_subfamily_id) payload.new_subfamily_id = parseInt(payload.new_subfamily_id);
    if (payload.source_id) payload.source_id = parseInt(payload.source_id);
    if (payload.tribe_id) payload.tribe_id = parseInt(payload.tribe_id);
    if (payload.subfamily_id) payload.subfamily_id = parseInt(payload.subfamily_id);
    if (payload.target_subfamily_id) payload.target_subfamily_id = parseInt(payload.target_subfamily_id);
    if (payload.source_tribe_id) payload.source_tribe_id = parseInt(payload.source_tribe_id);
    if (payload.surviving_tribe_id) payload.surviving_tribe_id = parseInt(payload.surviving_tribe_id);
    if (payload.year) payload.year = parseInt(payload.year);

    fetch('/api/reclassify', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload)
    })
    .then(r => r.json())
    .then(result => {
        if (result.success) {
            resultDiv.innerHTML = '<div class="success">' + result.message + '</div>';
            // Reload page after a short delay to refresh dropdowns and history
            setTimeout(() => location.reload(), 1500);
        } else {
            resultDiv.innerHTML = '<div class="error">' + result.error + '</div>';
        }
    })
    .catch(err => {
        resultDiv.innerHTML = '<div class="error">Request failed: ' + err.message + '</div>';
    });
}
</script>
""")


MANAGE_REGIONS_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Manage Regions</h1>

<div class="card" id="stats-card">
    <h2>Region Statistics</h2>
    <div id="stats-loading">Loading...</div>
</div>

<div class="card">
    <h2>Fix Hierarchy</h2>
    <p>Sets <code>parent_region_id</code> and <code>region_type</code> for all regions based on their names.
    Regions containing <code>-</code> are treated as subdivisions of the part before the dash.
    Regions with no parent and no dash are marked as countries.</p>
    <button type="button" onclick="fixHierarchy()">Fix Hierarchy</button>
    <div id="fix-result"></div>
</div>

<div class="card">
    <h2>Orphan Regions</h2>
    <p>These bare-name regions (e.g. "Florida", "Ontario") match subdivisions of canonical prefixed regions
    (e.g. "U.S.A.-Florida", "Canada-Ontario"). They can be merged into the canonical region.</p>
    <div id="orphan-loading">Loading...</div>
    <table id="orphan-table" style="display:none; width:100%; border-collapse:collapse;">
        <thead>
            <tr>
                <th style="text-align:left; padding:6px; border-bottom:1px solid #ccc;">Orphan Name</th>
                <th style="text-align:right; padding:6px; border-bottom:1px solid #ccc;">Dist.</th>
                <th style="text-align:left; padding:6px; border-bottom:1px solid #ccc;">Suggested Canonical</th>
                <th style="text-align:left; padding:6px; border-bottom:1px solid #ccc;">Action</th>
            </tr>
        </thead>
        <tbody id="orphan-tbody"></tbody>
    </table>
    <div id="orphan-empty" style="display:none; color:#666;">No orphan regions found.</div>
</div>

<script>
// Load stats on page load
fetch('/api/admin/region-stats')
    .then(r => r.json())
    .then(data => {
        let html = '<table style="border-collapse:collapse;">';
        html += '<tr><td style="padding:4px 12px 4px 0">Total regions:</td><td><strong>' + data.total + '</strong></td></tr>';
        html += '<tr><td style="padding:4px 12px 4px 0">Countries:</td><td>' + data.by_type.country + '</td></tr>';
        html += '<tr><td style="padding:4px 12px 4px 0">Subdivisions:</td><td>' + data.by_type.subdivision + '</td></tr>';
        html += '<tr><td style="padding:4px 12px 4px 0">Unknown type:</td><td>' + data.by_type.unknown + '</td></tr>';
        html += '<tr><td style="padding:4px 12px 4px 0">Have parent set:</td><td>' + data.with_parent + '</td></tr>';
        html += '</table>';
        document.getElementById('stats-loading').innerHTML = html;
    })
    .catch(e => { document.getElementById('stats-loading').innerHTML = '<div class="error">' + e.message + '</div>'; });

// Load orphans on page load
loadOrphans();

function loadOrphans() {
    document.getElementById('orphan-loading').style.display = '';
    document.getElementById('orphan-table').style.display = 'none';
    document.getElementById('orphan-empty').style.display = 'none';
    fetch('/api/admin/orphan-regions')
        .then(r => r.json())
        .then(data => {
            document.getElementById('orphan-loading').style.display = 'none';
            if (!data.orphans || data.orphans.length === 0) {
                document.getElementById('orphan-empty').style.display = '';
                return;
            }
            const tbody = document.getElementById('orphan-tbody');
            tbody.innerHTML = '';
            data.orphans.forEach(o => {
                const canonicalOptions = o.canonical.map(c =>
                    '<button onclick="mergeRegion(' + o.orphan_id + ',' + c.id + ',this)" style="margin-right:4px;margin-bottom:4px;">' + c.name + '</button>'
                ).join('');
                const tr = document.createElement('tr');
                tr.id = 'orphan-row-' + o.orphan_id;
                tr.innerHTML = '<td style="padding:6px;">' + o.name + '</td>' +
                    '<td style="padding:6px; text-align:right;">' + o.dist_count + '</td>' +
                    '<td style="padding:6px;">' + (canonicalOptions || '<em>none</em>') + '</td>' +
                    '<td style="padding:6px;"><span id="merge-status-' + o.orphan_id + '"></span></td>';
                tbody.appendChild(tr);
            });
            document.getElementById('orphan-table').style.display = '';
        })
        .catch(e => { document.getElementById('orphan-loading').innerHTML = '<div class="error">' + e.message + '</div>'; });
}

function mergeRegion(orphanId, canonicalId, btn) {
    const status = document.getElementById('merge-status-' + orphanId);
    status.textContent = 'Merging...';
    fetch('/api/admin/merge-region', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({orphan_id: orphanId, canonical_id: canonicalId})
    })
    .then(r => r.json())
    .then(data => {
        if (data.error) {
            status.innerHTML = '<span style="color:red">' + data.error + '</span>';
        } else {
            const row = document.getElementById('orphan-row-' + orphanId);
            if (row) row.remove();
            const remaining = document.getElementById('orphan-tbody').children.length;
            if (remaining === 0) {
                document.getElementById('orphan-table').style.display = 'none';
                document.getElementById('orphan-empty').style.display = '';
            }
        }
    })
    .catch(e => { status.innerHTML = '<span style="color:red">' + e.message + '</span>'; });
}

function fixHierarchy() {
    const resultDiv = document.getElementById('fix-result');
    resultDiv.textContent = 'Working...';
    fetch('/api/admin/fix-region-hierarchy', {method: 'POST'})
        .then(r => r.json())
        .then(data => {
            if (data.error) {
                resultDiv.innerHTML = '<div class="error">' + data.error + '</div>';
            } else {
                resultDiv.innerHTML = '<div class="success">Updated ' + data.updated + ' regions. Reload to see updated stats.</div>';
                loadOrphans();
            }
        })
        .catch(e => { resultDiv.innerHTML = '<div class="error">' + e.message + '</div>'; });
}
</script>
""")


# ============== Routes ==============

@app.route("/")
def dashboard():
    conn = get_db()
    cur = conn.cursor()

    stats = []
    for table, label in [("subfamilies", "Subfamilies"), ("sources", "Sources"), ("genera", "Genera"), ("species", "Species"),
                         ("species_synonyms", "Synonyms"), ("distributions", "Distributions"),
                         ("host_records", "Host Records")]:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        stats.append({"label": label, "count": cur.fetchone()[0]})

    cur.execute("SELECT citation_key, authors, year, title FROM sources ORDER BY id DESC LIMIT 5")
    recent_sources = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(DASHBOARD_TEMPLATE, stats=stats, recent_sources=recent_sources)


@app.route("/add-source", methods=["GET", "POST"])
def add_source():
    message = None
    success = False

    if request.method == "POST":
        conn = get_db()
        cur = conn.cursor()
        try:
            citation_key = request.form["citation_key"]
            cur.execute("""
                INSERT INTO sources (citation_key, authors, year, title, journal, volume, pages, doi, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (citation_key, request.form["authors"],
                  int(request.form["year"]), request.form["title"],
                  request.form.get("journal") or None,
                  request.form.get("volume") or None,
                  request.form.get("pages") or None,
                  request.form.get("doi") or None,
                  request.form.get("notes") or None))
            conn.commit()
            message = f"Added source: {citation_key}"
            success = True
        except sqlite3.IntegrityError:
            # Find next available suffix
            base_key = request.form["citation_key"].rstrip('abcdefghij')
            cur.execute("SELECT citation_key FROM sources WHERE citation_key LIKE ?", (base_key + '%',))
            existing = [r[0] for r in cur.fetchall()]
            for suffix in ['', 'a', 'b', 'c', 'd', 'e', 'f', 'g', 'h', 'i', 'j']:
                candidate = base_key + suffix
                if candidate not in existing:
                    message = f"Source '{request.form['citation_key']}' already exists. Try: {candidate}"
                    break
            else:
                message = f"Source '{request.form['citation_key']}' already exists"
        except Exception as e:
            message = str(e)
        conn.close()

    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT s.id, s.citation_key, s.authors, s.year, s.title,
            (SELECT COUNT(*) FROM subfamilies WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM tribes WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM genera WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM species WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM subspecies WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM genus_synonyms WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM species_synonyms WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM distributions WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM host_records WHERE source_id = s.id) +
            (SELECT COUNT(*) FROM taxonomic_changes WHERE source_id = s.id) AS usage_count
        FROM sources s
        ORDER BY s.year DESC, s.citation_key
    """)
    all_sources = [dict(r) for r in cur.fetchall()]
    conn.close()

    return render_template_string(ADD_SOURCE_TEMPLATE, message=message, success=success,
                                  all_sources=all_sources)


@app.route("/api/admin/delete-source", methods=["POST"])
def api_delete_source():
    source_id = request.json.get("id")
    if not source_id:
        return jsonify({"error": "id required"}), 400

    conn = get_db()
    cur = conn.cursor()

    # Check usage across all referencing tables
    cur.execute("""
        SELECT
            (SELECT COUNT(*) FROM subfamilies WHERE source_id = ?) +
            (SELECT COUNT(*) FROM tribes WHERE source_id = ?) +
            (SELECT COUNT(*) FROM genera WHERE source_id = ?) +
            (SELECT COUNT(*) FROM species WHERE source_id = ?) +
            (SELECT COUNT(*) FROM subspecies WHERE source_id = ?) +
            (SELECT COUNT(*) FROM genus_synonyms WHERE source_id = ?) +
            (SELECT COUNT(*) FROM species_synonyms WHERE source_id = ?) +
            (SELECT COUNT(*) FROM distributions WHERE source_id = ?) +
            (SELECT COUNT(*) FROM host_records WHERE source_id = ?) +
            (SELECT COUNT(*) FROM taxonomic_changes WHERE source_id = ?)
    """, (source_id,) * 10)
    usage = cur.fetchone()[0]

    if usage > 0:
        conn.close()
        return jsonify({"error": f"Cannot delete: source is referenced by {usage} record(s)."})

    cur.execute("DELETE FROM sources WHERE id = ?", (source_id,))
    conn.commit()
    conn.close()
    return jsonify({"deleted": source_id})


@app.route("/add-genus", methods=["GET", "POST"])
def add_genus():
    conn = get_db()
    cur = conn.cursor()
    message = None
    success = False

    if request.method == "POST":
        try:
            # Get source_id
            cur.execute("SELECT id FROM sources WHERE citation_key = ?", (request.form["source_key"],))
            source = cur.fetchone()
            if not source:
                raise ValueError("Source not found")

            # Get tribe_id if provided
            tribe_id = request.form.get("tribe_id") or None

            # Determine subfamily_id
            subfamily_id = None
            if tribe_id:
                cur.execute("SELECT subfamily_id FROM tribes WHERE id = ?", (tribe_id,))
                tribe_row = cur.fetchone()
                if tribe_row:
                    subfamily_id = tribe_row[0]
            if not subfamily_id:
                subfamily_id = request.form.get("subfamily_id") or None

            subgenus = request.form.get("subgenus") or None

            # Check if genus already exists
            cur.execute("SELECT id FROM genera WHERE name = ?", (request.form["name"],))
            if cur.fetchone():
                raise ValueError(f"Genus '{request.form['name']}' already exists")

            cur.execute("""
                INSERT INTO genera (tribe_id, subfamily_id, name, subgenus, author, year, source_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
            """, (tribe_id, subfamily_id, request.form["name"], subgenus, request.form["author"],
                  int(request.form["year"]), source[0]))
            conn.commit()
            message = f"Added genus: {request.form['name']} {request.form['author']}, {request.form['year']}"
            success = True
        except Exception as e:
            message = str(e)

    cur.execute("SELECT id, name FROM subfamilies ORDER BY name")
    subfamilies = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, name, subfamily_id FROM tribes ORDER BY name")
    tribes = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT citation_key, authors, year FROM sources ORDER BY year DESC, citation_key")
    sources = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(ADD_GENUS_TEMPLATE, subfamilies=subfamilies, tribes=tribes,
                                  sources=sources, message=message, success=success)


@app.route("/add-species", methods=["GET", "POST"])
def add_species():
    conn = get_db()
    cur = conn.cursor()
    message = None
    success = False

    if request.method == "POST":
        try:
            # Get genus_id
            cur.execute("SELECT id FROM genera WHERE name = ?", (request.form["genus"],))
            genus = cur.fetchone()
            if not genus:
                raise ValueError(f"Genus '{request.form['genus']}' not found")

            # Get source_id
            cur.execute("SELECT id FROM sources WHERE citation_key = ?", (request.form["source_key"],))
            source = cur.fetchone()
            if not source:
                raise ValueError(f"Source not found")

            original_genus = request.form.get("original_genus") or None

            cur.execute("""
                INSERT INTO species (genus_id, epithet, author, year, original_genus, source_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (genus[0], request.form["epithet"], request.form["author"],
                  int(request.form["year"]), original_genus, source[0]))
            conn.commit()
            message = f"Added: {request.form['genus']} {request.form['epithet']}"
            success = True
        except Exception as e:
            message = str(e)

    cur.execute("SELECT DISTINCT name FROM genera ORDER BY name")
    genera = [r[0] for r in cur.fetchall()]

    cur.execute("SELECT citation_key, authors, year FROM sources ORDER BY year DESC, citation_key")
    sources = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(ADD_SPECIES_TEMPLATE, genera=genera, sources=sources,
                                  message=message, success=success)


@app.route("/add-synonym", methods=["GET", "POST"])
def add_synonym():
    conn = get_db()
    cur = conn.cursor()
    message = None
    success = False

    if request.method == "POST":
        try:
            # Find valid species
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (request.form["genus"], request.form["epithet"]))
            species = cur.fetchone()
            if not species:
                raise ValueError(f"Species '{request.form['genus']} {request.form['epithet']}' not found")

            # Get source_id
            cur.execute("SELECT id FROM sources WHERE citation_key = ?", (request.form["source_key"],))
            source = cur.fetchone()
            if not source:
                raise ValueError("Source not found")

            original_genus = request.form.get("original_genus") or None

            cur.execute("""
                INSERT INTO species_synonyms
                (valid_species_id, synonym_epithet, author, year, original_genus, source_id)
                VALUES (?, ?, ?, ?, ?, ?)
            """, (species[0], request.form["syn_epithet"], request.form["syn_author"],
                  int(request.form["syn_year"]), original_genus, source[0]))
            conn.commit()
            message = f"Added synonym: {request.form['syn_epithet']} = {request.form['genus']} {request.form['epithet']}"
            success = True
        except Exception as e:
            message = str(e)

    cur.execute("SELECT DISTINCT name FROM genera ORDER BY name")
    genera = [r[0] for r in cur.fetchall()]

    cur.execute("SELECT citation_key, authors, year FROM sources ORDER BY year DESC")
    sources = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(ADD_SYNONYM_TEMPLATE, genera=genera, sources=sources,
                                  message=message, success=success)


@app.route("/add-distribution", methods=["GET", "POST"])
def add_distribution():
    conn = get_db()
    cur = conn.cursor()
    message = None
    success = False

    if request.method == "POST":
        try:
            # Find species
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (request.form["genus"], request.form["epithet"]))
            species = cur.fetchone()
            if not species:
                raise ValueError(f"Species not found")

            # Get or create region
            cur.execute("SELECT id FROM regions WHERE name = ?", (request.form["region"],))
            region = cur.fetchone()
            if not region:
                cur.execute("INSERT INTO regions (name, region_type) VALUES (?, 'unknown')",
                           (request.form["region"],))
                region_id = cur.lastrowid
            else:
                region_id = region[0]

            # Get source_id
            cur.execute("SELECT id FROM sources WHERE citation_key = ?", (request.form["source_key"],))
            source = cur.fetchone()
            if not source:
                raise ValueError("Source not found")

            cur.execute("""
                INSERT OR IGNORE INTO distributions (species_id, region_id, source_id)
                VALUES (?, ?, ?)
            """, (species[0], region_id, source[0]))
            conn.commit()
            message = f"Added: {request.form['genus']} {request.form['epithet']} in {request.form['region']}"
            success = True
        except Exception as e:
            message = str(e)

    cur.execute("SELECT DISTINCT name FROM genera ORDER BY name")
    genera = [r[0] for r in cur.fetchall()]

    cur.execute("SELECT DISTINCT name FROM regions ORDER BY name")
    regions = [r[0] for r in cur.fetchall()]

    cur.execute("SELECT citation_key, authors, year FROM sources ORDER BY year DESC")
    sources = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(ADD_DISTRIBUTION_TEMPLATE, genera=genera, regions=regions,
                                  sources=sources, message=message, success=success)


@app.route("/add-host", methods=["GET", "POST"])
def add_host():
    conn = get_db()
    cur = conn.cursor()
    message = None
    success = False

    if request.method == "POST":
        try:
            # Find parasitoid species
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (request.form["para_genus"], request.form["para_epithet"]))
            parasitoid = cur.fetchone()
            if not parasitoid:
                raise ValueError(f"Parasitoid species '{request.form['para_genus']} {request.form['para_epithet']}' not found")

            # Get source_id
            cur.execute("SELECT id FROM sources WHERE citation_key = ?", (request.form["source_key"],))
            source = cur.fetchone()
            if not source:
                raise ValueError("Source not found")

            # Get or create host taxon
            host_family = request.form["host_family"]
            host_genus = request.form.get("host_genus") or None
            host_species = request.form.get("host_species") or None
            plant_host = request.form.get("plant_host") or None

            cur.execute("""
                SELECT id FROM host_taxa
                WHERE family = ? AND (genus = ? OR (genus IS NULL AND ? IS NULL))
                AND (species = ? OR (species IS NULL AND ? IS NULL))
                AND (plant_host = ? OR (plant_host IS NULL AND ? IS NULL))
            """, (host_family, host_genus, host_genus, host_species, host_species, plant_host, plant_host))
            host = cur.fetchone()

            if host:
                host_id = host[0]
            else:
                cur.execute("""
                    INSERT INTO host_taxa (family, genus, species, plant_host)
                    VALUES (?, ?, ?, ?)
                """, (host_family, host_genus, host_species, plant_host))
                host_id = cur.lastrowid

            # Insert host record
            cur.execute("""
                INSERT OR IGNORE INTO host_records (parasitoid_species_id, host_id, source_id)
                VALUES (?, ?, ?)
            """, (parasitoid[0], host_id, source[0]))

            conn.commit()
            host_name = f"{host_genus or ''} {host_species or ''}".strip() or host_family
            message = f"Added: {request.form['para_genus']} {request.form['para_epithet']} reared from {host_name}"
            success = True
        except Exception as e:
            message = str(e)

    # Get data for dropdowns
    cur.execute("SELECT DISTINCT name FROM genera ORDER BY name")
    genera = [r[0] for r in cur.fetchall()]

    cur.execute("SELECT DISTINCT family FROM host_taxa WHERE family IS NOT NULL ORDER BY family")
    families = [r[0] for r in cur.fetchall()]

    cur.execute("SELECT citation_key, authors, year FROM sources ORDER BY year DESC")
    sources = [dict(r) for r in cur.fetchall()]

    # Get recent host records
    cur.execute("""
        SELECT g.name as para_genus, s.epithet as para_epithet,
               h.family as host_family, h.genus as host_genus, h.species as host_species, h.plant_host
        FROM host_records hr
        JOIN species s ON hr.parasitoid_species_id = s.id
        JOIN genera g ON s.genus_id = g.id
        JOIN host_taxa h ON hr.host_id = h.id
        ORDER BY hr.id DESC
        LIMIT 10
    """)
    recent_hosts = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(ADD_HOST_TEMPLATE, genera=genera, families=families,
                                  sources=sources, recent_hosts=recent_hosts,
                                  message=message, success=success)


@app.route("/batch")
def batch():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT citation_key, authors, year, title FROM sources ORDER BY year DESC")
    sources = [dict(r) for r in cur.fetchall()]
    conn.close()
    return render_template_string(BATCH_TEMPLATE, sources=sources)


@app.route("/search")
def search():
    query = request.args.get("q", "")
    conn = get_db()
    cur = conn.cursor()

    pattern = f"%{query}%"

    cur.execute("""
        SELECT g.name, g.subgenus, g.author, g.year, t.name as tribe, sf.name as subfamily
        FROM genera g
        LEFT JOIN tribes t ON g.tribe_id = t.id
        LEFT JOIN subfamilies sf ON g.subfamily_id = sf.id
        WHERE g.name LIKE ? OR g.subgenus LIKE ?
        LIMIT 20
    """, (pattern, pattern))
    genera = [dict(r) for r in cur.fetchall()]

    cur.execute("""
        SELECT g.name as genus, s.epithet, s.author, s.year, s.original_genus
        FROM species s
        JOIN genera g ON s.genus_id = g.id
        WHERE s.epithet LIKE ? OR g.name LIKE ?
        LIMIT 20
    """, (pattern, pattern))
    species = [dict(r) for r in cur.fetchall()]

    conn.close()
    return render_template_string(SEARCH_TEMPLATE, query=query, genera=genera, species=species)


@app.route("/browse")
def browse():
    return render_template_string(BROWSE_TEMPLATE)


# ── Browse API endpoints ───────────────────────────────────────────────────────

@app.route("/api/browse/tree")
def api_browse_tree():
    conn = get_db()
    rows = conn.execute("""
        SELECT sf.id, sf.name,
               COUNT(DISTINCT g.id) AS genera_count,
               COUNT(DISTINCT s.id) AS species_count
        FROM subfamilies sf
        LEFT JOIN genera g ON g.subfamily_id = sf.id
        LEFT JOIN species s ON s.genus_id = g.id
        GROUP BY sf.id
        ORDER BY sf.name
    """).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/browse/subfamily/<int:sf_id>")
def api_browse_subfamily(sf_id):
    conn = get_db()
    tribes = conn.execute("""
        SELECT t.id, t.name,
               COUNT(DISTINCT g.id) AS genera_count,
               COUNT(DISTINCT s.id) AS species_count
        FROM tribes t
        JOIN genera g ON g.tribe_id = t.id
        LEFT JOIN species s ON s.genus_id = g.id
        WHERE t.subfamily_id = ?
        GROUP BY t.id
        ORDER BY t.name
    """, (sf_id,)).fetchall()
    genera = conn.execute("""
        SELECT g.id, g.name, COUNT(s.id) AS species_count
        FROM genera g
        LEFT JOIN species s ON s.genus_id = g.id
        WHERE g.subfamily_id = ? AND g.tribe_id IS NULL
        GROUP BY g.id
        ORDER BY g.name
    """, (sf_id,)).fetchall()
    conn.close()
    return jsonify({"tribes": [dict(t) for t in tribes], "genera": [dict(g) for g in genera]})


@app.route("/api/browse/tribe/<int:tribe_id>")
def api_browse_tribe(tribe_id):
    conn = get_db()
    rows = conn.execute("""
        SELECT g.id, g.name, COUNT(s.id) AS species_count
        FROM genera g
        LEFT JOIN species s ON s.genus_id = g.id
        WHERE g.tribe_id = ?
        GROUP BY g.id
        ORDER BY g.name
    """, (tribe_id,)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/browse/genus/<int:genus_id>")
def api_browse_genus(genus_id):
    conn = get_db()
    rows = conn.execute("""
        SELECT id, epithet, author, year
        FROM species
        WHERE genus_id = ?
        ORDER BY epithet
    """, (genus_id,)).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/browse/search")
def api_browse_search():
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify({"subfamilies": [], "genera": [], "species": []})
    pattern = "%" + q + "%"
    conn = get_db()

    subfamilies = conn.execute("""
        SELECT id, name FROM subfamilies WHERE name LIKE ? ORDER BY name LIMIT 5
    """, (pattern,)).fetchall()

    genera = conn.execute("""
        SELECT DISTINCT g.id, g.name,
               sf.name AS subfamily,
               t.name AS tribe,
               COUNT(DISTINCT s.id) AS species_count
        FROM genera g
        JOIN subfamilies sf ON g.subfamily_id = sf.id
        LEFT JOIN tribes t ON g.tribe_id = t.id
        LEFT JOIN species s ON s.genus_id = g.id
        WHERE g.name LIKE ?
           OR g.id IN (SELECT valid_genus_id FROM genus_synonyms WHERE synonym_name LIKE ?)
        GROUP BY g.id
        ORDER BY g.name
        LIMIT 20
    """, (pattern, pattern)).fetchall()

    species = conn.execute("""
        SELECT DISTINCT s.id, g.name AS genus, s.epithet, s.author, s.year,
               sf.name AS subfamily
        FROM species s
        JOIN genera g ON s.genus_id = g.id
        JOIN subfamilies sf ON g.subfamily_id = sf.id
        WHERE s.epithet LIKE ?
           OR s.id IN (SELECT valid_species_id FROM species_synonyms WHERE epithet LIKE ?)
        ORDER BY s.epithet, g.name
        LIMIT 100
    """, (pattern, pattern)).fetchall()

    conn.close()
    return jsonify({
        "subfamilies": [dict(r) for r in subfamilies],
        "genera": [dict(r) for r in genera],
        "species": [dict(r) for r in species],
    })


@app.route("/api/browse/detail/<string:taxon_type>/<int:taxon_id>")
def api_browse_detail(taxon_type, taxon_id):
    conn = get_db()
    result = {}

    if taxon_type == "subfamily":
        sf = conn.execute("SELECT * FROM subfamilies WHERE id=?", (taxon_id,)).fetchone()
        if not sf:
            conn.close()
            return jsonify({"error": "not found"}), 404
        tribes = conn.execute("""
            SELECT t.id, t.name,
                   COUNT(DISTINCT g.id) AS genera_count,
                   COUNT(DISTINCT s.id) AS species_count
            FROM tribes t
            JOIN genera g ON g.tribe_id = t.id
            LEFT JOIN species s ON s.genus_id = g.id
            WHERE t.subfamily_id = ?
            GROUP BY t.id ORDER BY t.name
        """, (taxon_id,)).fetchall()
        totals = conn.execute("""
            SELECT COUNT(DISTINCT g.id) AS total_genera,
                   COUNT(DISTINCT s.id) AS total_species
            FROM genera g
            LEFT JOIN species s ON s.genus_id = g.id
            WHERE g.subfamily_id = ?
        """, (taxon_id,)).fetchone()
        untribed = conn.execute("""
            SELECT COUNT(*) FROM genera WHERE subfamily_id=? AND tribe_id IS NULL
        """, (taxon_id,)).fetchone()[0]
        result = dict(sf)
        result["type"] = "subfamily"
        result["tribes"] = [dict(t) for t in tribes]
        result["total_genera"] = totals["total_genera"]
        result["total_species"] = totals["total_species"]
        result["untribed_genera"] = untribed

    elif taxon_type == "tribe":
        t = conn.execute("""
            SELECT t.*, sf.name AS subfamily, sf.id AS subfamily_id
            FROM tribes t JOIN subfamilies sf ON t.subfamily_id = sf.id
            WHERE t.id=?
        """, (taxon_id,)).fetchone()
        if not t:
            conn.close()
            return jsonify({"error": "not found"}), 404
        genera = conn.execute("""
            SELECT g.id, g.name, COUNT(s.id) AS species_count
            FROM genera g LEFT JOIN species s ON s.genus_id = g.id
            WHERE g.tribe_id = ?
            GROUP BY g.id ORDER BY g.name
        """, (taxon_id,)).fetchall()
        total_sp = conn.execute("""
            SELECT COUNT(s.id) FROM genera g
            LEFT JOIN species s ON s.genus_id = g.id
            WHERE g.tribe_id = ?
        """, (taxon_id,)).fetchone()[0]
        result = dict(t)
        result["type"] = "tribe"
        result["genera"] = [dict(g) for g in genera]
        result["total_species"] = total_sp

    elif taxon_type == "genus":
        g = conn.execute("""
            SELECT g.*, t.name AS tribe, t.id AS tribe_id,
                   sf.name AS subfamily, sf.id AS subfamily_id
            FROM genera g
            LEFT JOIN tribes t ON g.tribe_id = t.id
            JOIN subfamilies sf ON g.subfamily_id = sf.id
            WHERE g.id=?
        """, (taxon_id,)).fetchone()
        if not g:
            conn.close()
            return jsonify({"error": "not found"}), 404
        synonyms = conn.execute(
            "SELECT * FROM genus_synonyms WHERE valid_genus_id=? ORDER BY year", (taxon_id,)
        ).fetchall()
        type_sp = conn.execute("""
            SELECT s.epithet FROM type_designations td
            JOIN species s ON td.type_species_id = s.id
            WHERE td.genus_id = ?
            LIMIT 1
        """, (taxon_id,)).fetchone()
        species_list = conn.execute("""
            SELECT id, epithet, author, year, status
            FROM species WHERE genus_id=? ORDER BY epithet
        """, (taxon_id,)).fetchall()
        result = dict(g)
        result["type"] = "genus"
        result["synonyms"] = [dict(s) for s in synonyms]
        result["type_species"] = type_sp["epithet"] if type_sp else None
        result["species"] = [dict(s) for s in species_list]
        result["species_count"] = len(species_list)

    elif taxon_type == "species":
        s = conn.execute("""
            SELECT s.*, g.name AS genus, g.id AS genus_id,
                   t.name AS tribe, t.id AS tribe_id,
                   sf.name AS subfamily, sf.id AS subfamily_id
            FROM species s
            JOIN genera g ON s.genus_id = g.id
            LEFT JOIN tribes t ON g.tribe_id = t.id
            JOIN subfamilies sf ON g.subfamily_id = sf.id
            WHERE s.id=?
        """, (taxon_id,)).fetchone()
        if not s:
            conn.close()
            return jsonify({"error": "not found"}), 404
        synonyms = conn.execute(
            "SELECT * FROM species_synonyms WHERE valid_species_id=? ORDER BY year", (taxon_id,)
        ).fetchall()
        subspecies = conn.execute(
            "SELECT * FROM subspecies WHERE species_id=? ORDER BY epithet", (taxon_id,)
        ).fetchall()
        distribution = conn.execute("""
            SELECT r.name FROM distributions d
            JOIN regions r ON d.region_id = r.id
            WHERE d.species_id=? ORDER BY r.name
        """, (taxon_id,)).fetchall()
        hosts = conn.execute("""
            SELECT ht.family, ht.genus, ht.species, ht.plant_host
            FROM host_records hr
            JOIN host_taxa ht ON hr.host_id = ht.id
            WHERE hr.parasitoid_species_id=?
        """, (taxon_id,)).fetchall()
        result = dict(s)
        result["type"] = "species"
        result["synonyms"] = [dict(syn) for syn in synonyms]
        result["subspecies"] = [dict(ss) for ss in subspecies]
        result["distribution"] = [r["name"] for r in distribution]
        result["hosts"] = [dict(h) for h in hosts]

    conn.close()
    return jsonify(result)


@app.route("/explore")
def explore():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT id, name FROM subfamilies ORDER BY name")
    subfamilies = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT id, name, subfamily_id FROM tribes ORDER BY name")
    tribes = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT id, name FROM regions ORDER BY name")
    regions = [dict(r) for r in cur.fetchall()]
    conn.close()
    return render_template_string(EXPLORE_TEMPLATE, subfamilies=subfamilies, tribes=tribes, regions=regions)


# ============== API Routes ==============

@app.route("/api/explore")
def api_explore():
    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 50, type=int)
    per_page = min(per_page, 200)

    q = request.args.get("q", "").strip()
    subfamily_id = request.args.get("subfamily_id", "", type=str)
    tribe_id = request.args.get("tribe_id", "", type=str)
    genus = request.args.get("genus", "").strip()
    species = request.args.get("species", "").strip()
    region_id = request.args.get("region_id", "", type=str)
    host = request.args.get("host", "").strip()
    status = request.args.get("status", "").strip()

    base_from = "FROM species s JOIN genera g ON s.genus_id = g.id LEFT JOIN tribes t ON g.tribe_id = t.id LEFT JOIN subfamilies sf ON g.subfamily_id = sf.id"
    joins = []
    where = ["g.subfamily_id IS NOT NULL"]
    params = []

    if q:
        joins.append("LEFT JOIN genus_synonyms gs ON gs.valid_genus_id = g.id")
        joins.append("LEFT JOIN species_synonyms ss ON ss.valid_species_id = s.id")
        like_q = f"%{q}%"
        where.append("(g.name LIKE ? OR s.epithet LIKE ? OR gs.synonym_name LIKE ? OR ss.synonym_epithet LIKE ?)")
        params.extend([like_q, like_q, like_q, like_q])

    if subfamily_id:
        where.append("g.subfamily_id = ?")
        params.append(int(subfamily_id))

    if tribe_id:
        where.append("g.tribe_id = ?")
        params.append(int(tribe_id))

    if genus:
        where.append("g.name LIKE ?")
        params.append(f"{genus}%")

    if species:
        where.append("s.epithet LIKE ?")
        params.append(f"{species}%")

    if region_id:
        joins.append("JOIN distributions d ON d.species_id = s.id")
        where.append("d.region_id = ?")
        params.append(int(region_id))

    if host:
        joins.append("JOIN host_records hr ON hr.parasitoid_species_id = s.id")
        joins.append("JOIN host_taxa ht ON hr.host_id = ht.id")
        like_host = f"%{host}%"
        where.append("(ht.family LIKE ? OR ht.genus LIKE ? OR ht.species LIKE ?)")
        params.extend([like_host, like_host, like_host])

    if status:
        where.append("s.status = ?")
        params.append(status)

    join_clause = " ".join(joins)
    where_clause = " AND ".join(where)

    conn = get_db()
    cur = conn.cursor()

    count_sql = f"SELECT COUNT(DISTINCT s.id) {base_from} {join_clause} WHERE {where_clause}"
    cur.execute(count_sql, params)
    total = cur.fetchone()[0]

    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    offset = (page - 1) * per_page

    results_sql = f"""SELECT DISTINCT s.id, sf.name as subfamily, t.name as tribe,
        g.name as genus, s.epithet, s.author, s.year, s.status
        {base_from} {join_clause}
        WHERE {where_clause}
        ORDER BY sf.name, t.name, g.name, s.epithet
        LIMIT ? OFFSET ?"""
    cur.execute(results_sql, params + [per_page, offset])
    results = [dict(r) for r in cur.fetchall()]

    conn.close()
    return jsonify({"results": results, "total": total, "page": page, "per_page": per_page, "pages": pages})


@app.route("/api/zotero-search")
def api_zotero_search():
    query = request.args.get("q", "")
    results = search_zotero(query)
    if results == "locked":
        return jsonify({"error": "Zotero database is locked. Close Zotero desktop and try again, or add the source manually."})
    if results is None:
        return jsonify({"error": "Could not find Zotero database. Check ZOTERO_DB_PATHS in admin_app.py"})
    if len(results) == 0:
        return jsonify({"error": f"No results found for '{query}'"})
    return jsonify(results)


@app.route("/reclassify")
def reclassify():
    conn = get_db()
    cur = conn.cursor()

    cur.execute("SELECT id, name FROM subfamilies ORDER BY name")
    subfamilies = [dict(r) for r in cur.fetchall()]

    cur.execute("""
        SELECT t.id, t.name, t.subfamily_id, sf.name as subfamily_name
        FROM tribes t
        LEFT JOIN subfamilies sf ON t.subfamily_id = sf.id
        ORDER BY t.name
    """)
    tribes = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, name FROM genera ORDER BY name")
    genera = [dict(r) for r in cur.fetchall()]

    cur.execute("SELECT id, citation_key, authors, year FROM sources ORDER BY year DESC, citation_key")
    sources = [dict(r) for r in cur.fetchall()]

    changes = get_recent_changes(conn)

    conn.close()
    return render_template_string(RECLASSIFY_TEMPLATE,
                                  subfamilies=subfamilies, tribes=tribes, genera=genera,
                                  sources=sources, changes=changes, message=None, success=False)


@app.route("/api/taxon-info")
def api_taxon_info():
    taxon_type = request.args.get("type", "")
    name = request.args.get("name", "")

    conn = get_db()
    cur = conn.cursor()

    if taxon_type == "genus":
        cur.execute("""
            SELECT g.id, g.name, g.tribe_id, g.subfamily_id,
                   t.name as tribe, sf.name as subfamily
            FROM genera g
            LEFT JOIN tribes t ON g.tribe_id = t.id
            LEFT JOIN subfamilies sf ON g.subfamily_id = sf.id
            WHERE g.name = ?
        """, (name,))
        row = cur.fetchone()
        conn.close()
        if not row:
            return jsonify({"error": "Not found"})
        return jsonify({
            "id": row[0], "name": row[1], "tribe_id": row[2], "subfamily_id": row[3],
            "tribe": row[4], "subfamily": row[5]
        })

    conn.close()
    return jsonify({"error": "Unknown type"})


@app.route("/api/reclassify-preview")
def api_reclassify_preview():
    op = request.args.get("op", "")
    conn = get_db()
    cur = conn.cursor()

    if op == "promote_tribe":
        tribe_id = request.args.get("tribe_id")
        cur.execute("SELECT id, name FROM genera WHERE tribe_id = ? ORDER BY name", (tribe_id,))
        genera = cur.fetchall()
        conn.close()
        return jsonify({
            "genera_count": len(genera),
            "genera_names": [g[1] for g in genera]
        })

    elif op == "demote_subfamily":
        sf_id = request.args.get("subfamily_id")
        cur.execute("SELECT id, name FROM genera WHERE subfamily_id = ? ORDER BY name", (sf_id,))
        genera = cur.fetchall()
        conn.close()
        return jsonify({
            "genera_count": len(genera),
            "genera_names": [g[1] for g in genera]
        })

    elif op == "merge_tribes":
        tribe_id = request.args.get("tribe_id")
        cur.execute("SELECT id, name FROM genera WHERE tribe_id = ? ORDER BY name", (tribe_id,))
        genera = cur.fetchall()
        conn.close()
        return jsonify({
            "genera_count": len(genera),
            "genera_names": [g[1] for g in genera]
        })

    conn.close()
    return jsonify({"error": "Unknown operation"})


@app.route("/api/reclassify", methods=["POST"])
def api_reclassify():
    try:
        payload = request.json
        op = payload["operation"]
        is_correction = payload.get("is_correction", False)

        conn = get_db()
        cur = conn.cursor()

        if op == "move_genus":
            result = move_genus(
                conn,
                genus_id=payload["genus_id"],
                new_tribe_id=payload.get("new_tribe_id"),
                new_subfamily_id=payload["new_subfamily_id"],
                source_id=payload["source_id"],
                notes=payload.get("notes"),
                is_correction=is_correction,
            )
            msg = f"Moved genus {result['genus']} ({result['change_type']})"

        elif op == "move_species":
            # Look up species and genus IDs from names
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (payload["genus"], payload["epithet"]))
            sp = cur.fetchone()
            if not sp:
                return jsonify({"success": False, "error": f"Species '{payload['genus']} {payload['epithet']}' not found"})

            cur.execute("SELECT id FROM genera WHERE name = ?", (payload["new_genus"],))
            ng = cur.fetchone()
            if not ng:
                return jsonify({"success": False, "error": f"Genus '{payload['new_genus']}' not found"})

            result = move_species(
                conn,
                species_id=sp[0],
                new_genus_id=ng[0],
                source_id=payload["source_id"],
                notes=payload.get("notes"),
                is_correction=is_correction,
            )
            msg = f"Transferred {result['species']} ({result['change_type']})"

        elif op == "promote_tribe":
            result = promote_tribe(
                conn,
                tribe_id=payload["tribe_id"],
                sf_author=payload["author"],
                sf_year=int(payload["year"]),
                source_id=payload["source_id"],
                notes=payload.get("notes"),
            )
            msg = f"Promoted {result['tribe']} to {result['new_subfamily']} ({result['genera_moved']} genera moved)"

        elif op == "demote_subfamily":
            result = demote_subfamily(
                conn,
                subfamily_id=payload["subfamily_id"],
                target_subfamily_id=payload["target_subfamily_id"],
                tribe_author=payload.get("author", ""),
                tribe_year=int(payload["year"]) if payload.get("year") else None,
                source_id=payload["source_id"],
                notes=payload.get("notes"),
            )
            msg = f"Demoted {result['subfamily']} to {result['new_tribe']} under {result['target_subfamily']} ({result['genera_moved']} genera moved)"

        elif op == "merge_tribes":
            result = merge_tribes(
                conn,
                source_tribe_id=payload["source_tribe_id"],
                surviving_tribe_id=payload["surviving_tribe_id"],
                source_id=payload["source_id"],
                notes=payload.get("notes"),
            )
            msg = f"Merged {result['merged']} into {result['into']} ({result['genera_moved']} genera moved)"

        else:
            return jsonify({"success": False, "error": f"Unknown operation: {op}"})

        return jsonify({"success": True, "message": msg})

    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


@app.route("/api/batch-import", methods=["POST"])
def api_batch_import():
    try:
        payload = request.json
        source_key = payload["source_key"]
        data = payload["data"]

        conn = get_db()
        cur = conn.cursor()

        # Get source_id
        cur.execute("SELECT id FROM sources WHERE citation_key = ?", (source_key,))
        source = cur.fetchone()
        if not source:
            return jsonify({"success": False, "error": "Source not found"})
        source_id = source[0]

        counts = {"genera": 0, "species": 0, "synonyms": 0, "distributions": 0, "hosts": 0}
        skipped = []

        # Import new genera first (so species can reference them)
        for g in data.get("new_genera", []):
            cur.execute("SELECT id FROM genera WHERE name = ?", (g["name"],))
            if cur.fetchone():
                skipped.append(f"Genus '{g['name']}' already exists")
                continue
            try:
                # Get tribe_id if provided, auto-link to subfamily
                tribe_id = None
                subfamily_id = None
                if g.get("tribe"):
                    cur.execute("SELECT id, subfamily_id FROM tribes WHERE name = ?", (g["tribe"],))
                    tribe = cur.fetchone()
                    if tribe:
                        tribe_id = tribe[0]
                        subfamily_id = tribe[1]
                    elif g.get("subfamily"):
                        # Create tribe under the given subfamily
                        cur.execute("SELECT id FROM subfamilies WHERE name = ?", (g["subfamily"].upper(),))
                        sf = cur.fetchone()
                        sf_id = sf[0] if sf else None
                        subfamily_id = sf_id
                        cur.execute("INSERT OR IGNORE INTO tribes (subfamily_id, name, source_id) VALUES (?, ?, ?)",
                                    (sf_id, g["tribe"], source_id))
                        cur.execute("SELECT id FROM tribes WHERE name = ?", (g["tribe"],))
                        tribe_id = cur.fetchone()[0]
                if not subfamily_id and g.get("subfamily"):
                    cur.execute("SELECT id FROM subfamilies WHERE name = ?", (g["subfamily"].upper(),))
                    sf = cur.fetchone()
                    if sf:
                        subfamily_id = sf[0]

                cur.execute("""
                    INSERT INTO genera (tribe_id, subfamily_id, name, subgenus, author, year, source_id)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                """, (tribe_id, subfamily_id, g["name"], g.get("subgenus"), g["author"], g["year"], source_id))
                counts["genera"] += 1
            except sqlite3.IntegrityError as e:
                skipped.append(f"Genus '{g['name']}': {e}")

        # Import new species
        for sp in data.get("new_species", []):
            cur.execute("SELECT id FROM genera WHERE name = ?", (sp["genus"],))
            genus = cur.fetchone()
            if not genus:
                skipped.append(f"Species '{sp['genus']} {sp['epithet']}': genus '{sp['genus']}' not found")
                continue
            try:
                cur.execute("""
                    INSERT INTO species (genus_id, epithet, author, year, source_id)
                    VALUES (?, ?, ?, ?, ?)
                """, (genus[0], sp["epithet"], sp["author"], sp["year"], source_id))
                counts["species"] += 1
            except sqlite3.IntegrityError:
                skipped.append(f"Species '{sp['genus']} {sp['epithet']}' already exists")

        # Import synonyms
        for syn in data.get("new_synonyms", []):
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (syn["genus"], syn["epithet"]))
            species = cur.fetchone()
            if not species:
                skipped.append(f"Synonym for '{syn['genus']} {syn['epithet']}': valid species not found")
                continue
            try:
                cur.execute("""
                    INSERT INTO species_synonyms
                    (valid_species_id, synonym_epithet, author, year, original_genus, source_id)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (species[0], syn["syn_epithet"], syn["syn_author"],
                      syn["syn_year"], syn.get("original_genus"), source_id))
                counts["synonyms"] += 1
                # Check if the synonym species has distributions that will transfer
                cur.execute("""
                    SELECT COUNT(*) FROM distributions d
                    JOIN species s ON d.species_id = s.id
                    JOIN genera g ON s.genus_id = g.id
                    WHERE g.name = ? AND s.epithet = ?
                """, (syn["genus"], syn["syn_epithet"]))
                dist_count = cur.fetchone()[0]
                if dist_count > 0:
                    skipped.append(f"Note: {syn['syn_epithet']} has {dist_count} distribution records that will transfer to {syn['genus']} {syn['epithet']} on export")
            except sqlite3.IntegrityError:
                skipped.append(f"Synonym '{syn['syn_epithet']}' for '{syn['genus']} {syn['epithet']}' already exists")

        # Import distributions
        for d in data.get("distributions", []):
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (d["genus"], d["epithet"]))
            species = cur.fetchone()
            if not species:
                skipped.append(f"Distribution for '{d['genus']} {d['epithet']}': species not found")
                continue

            if d.get("country"):
                region_name = resolve_region(d["country"], d.get("state"))
                country_canonical = resolve_region(d["country"])
                rtype = "subdivision" if d.get("state") else "country"
            elif d.get("region"):
                region_name = d["region"]
                country_canonical = None
                rtype = "unknown"
            else:
                skipped.append(f"Distribution for '{d['genus']} {d['epithet']}': no region/country field")
                continue

            cur.execute("SELECT id FROM regions WHERE name = ?", (region_name,))
            row = cur.fetchone()
            if not row:
                cur.execute("INSERT INTO regions (name, region_type) VALUES (?, ?)", (region_name, rtype))
                region_id = cur.lastrowid
                if country_canonical and d.get("state"):
                    cur.execute("SELECT id FROM regions WHERE name = ?", (country_canonical,))
                    parent = cur.fetchone()
                    if not parent:
                        cur.execute("INSERT INTO regions (name, region_type) VALUES (?, 'country')", (country_canonical,))
                        parent_id = cur.lastrowid
                    else:
                        parent_id = parent[0]
                    cur.execute("UPDATE regions SET parent_region_id=? WHERE id=?", (parent_id, region_id))
            else:
                region_id = row[0]

            cur.execute("INSERT OR IGNORE INTO distributions (species_id, region_id, source_id) VALUES (?,?,?)",
                        (species[0], region_id, source_id))
            counts["distributions"] += 1

        # Import host records
        for h in data.get("host_records", []):
            cur.execute("""
                SELECT s.id FROM species s
                JOIN genera g ON s.genus_id = g.id
                WHERE g.name = ? AND s.epithet = ?
            """, (h["genus"], h["epithet"]))
            parasitoid = cur.fetchone()
            if not parasitoid:
                skipped.append(f"Host record for '{h['genus']} {h['epithet']}': parasitoid not found")
                continue

            # Get or create host taxon
            host_family = h.get("host_family", "Unknown")
            host_genus = h.get("host_genus")
            host_species = h.get("host_species")
            plant_host = h.get("plant_host")

            cur.execute("""
                SELECT id FROM host_taxa
                WHERE family = ? AND (genus = ? OR (genus IS NULL AND ? IS NULL))
                AND (species = ? OR (species IS NULL AND ? IS NULL))
            """, (host_family, host_genus, host_genus, host_species, host_species))
            host = cur.fetchone()

            if host:
                host_id = host[0]
            else:
                cur.execute("""
                    INSERT INTO host_taxa (family, genus, species, plant_host)
                    VALUES (?, ?, ?, ?)
                """, (host_family, host_genus, host_species, plant_host))
                host_id = cur.lastrowid

            cur.execute("""
                INSERT OR IGNORE INTO host_records (parasitoid_species_id, host_id, source_id)
                VALUES (?, ?, ?)
            """, (parasitoid[0], host_id, source_id))
            counts["hosts"] += 1

        conn.commit()
        conn.close()

        return jsonify({
            "success": True,
            "message": f"Imported {counts['genera']} genera, {counts['species']} species, {counts['synonyms']} synonyms, {counts['distributions']} distributions, {counts['hosts']} host records",
            "skipped": skipped
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})


EXPORT_TEMPLATE = BASE_TEMPLATE.replace("{% block content %}{% endblock %}", """
<h1>Export Data</h1>
<p>Export data as JSON for website integration (maps, species popups, host records, etc.).</p>

<form class="inline-form">
    <label>Subfamily:
        <select id="subfamily-select">
            {% for s in subfamilies %}
            <option value="{{ s.name }}">{{ s.name }}</option>
            {% endfor %}
        </select>
    </label>
    <label>Export type:
        <select id="export-type">
            <option value="nomenclature">Nomenclature</option>
            <option value="distributions">Distributions</option>
            <option value="hosts">Host Records</option>
        </select>
    </label>
    <button type="button" onclick="previewExport()">Preview</button>
    <button type="button" onclick="downloadExport()">Download JSON</button>
</form>

<div id="export-stats" style="margin-top: 15px;"></div>
<pre id="export-preview" style="max-height: 500px; overflow-y: auto; background: #f5f5f5; padding: 15px; border-radius: 4px; display: none; font-size: 13px;"></pre>

<script>
function getExportUrl() {
    const subfamily = document.getElementById('subfamily-select').value;
    const type = document.getElementById('export-type').value;
    return '/api/export-' + type + '?subfamily=' + encodeURIComponent(subfamily);
}
function previewExport() {
    const preview = document.getElementById('export-preview');
    const stats = document.getElementById('export-stats');
    stats.textContent = 'Loading...';
    preview.style.display = 'none';
    fetch(getExportUrl())
        .then(r => r.json())
        .then(data => {
            const type = document.getElementById('export-type').value;
            if (type === 'hosts')
                stats.innerHTML = '<strong>' + data.species_count + ' species, ' + data.total_host_records + ' host records</strong>';
            else if (type === 'nomenclature')
                stats.innerHTML = '<strong>' + Object.keys(data.genera).length + ' genera</strong>';
            else
                stats.innerHTML = '<strong>' + Object.keys(data).length + ' genera with distributions</strong>';
            preview.textContent = JSON.stringify(data, null, 2);
            preview.style.display = 'block';
        })
        .catch(e => { stats.textContent = 'Error: ' + e; });
}
function downloadExport() {
    const subfamily = document.getElementById('subfamily-select').value;
    const type = document.getElementById('export-type').value;
    fetch(getExportUrl())
        .then(r => r.json())
        .then(data => {
            const blob = new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'});
            const a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = subfamily.toLowerCase() + '_' + type + '.json';
            a.click();
        });
}
</script>
""")


@app.route("/export")
def export_page():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT name FROM subfamilies ORDER BY name")
    subfamilies = [{"name": r[0]} for r in cur.fetchall()]
    conn.close()
    return render_template_string(EXPORT_TEMPLATE, subfamilies=subfamilies)


@app.route("/api/export-hosts")
def api_export_hosts():
    from collections import defaultdict
    subfamily = request.args.get("subfamily", "")
    if not subfamily:
        return jsonify({"error": "subfamily parameter required"}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT g.name, s.epithet, s.author, s.year,
               ht.family, ht.genus, ht.species, ht.plant_host
        FROM host_records hr
        JOIN species s ON hr.parasitoid_species_id = s.id
        JOIN genera g ON s.genus_id = g.id
        JOIN subfamilies subfam ON g.subfamily_id = subfam.id
        JOIN host_taxa ht ON hr.host_id = ht.id
        WHERE UPPER(subfam.name) = UPPER(?)
        ORDER BY g.name, s.epithet, ht.family, ht.genus, ht.species
    """, (subfamily,))

    rows = cur.fetchall()
    conn.close()

    by_species = defaultdict(lambda: {"author": "", "year": None, "hosts": []})
    for r in rows:
        key = f"{r[0]} {r[1]}"
        by_species[key]["author"] = r[2]
        by_species[key]["year"] = r[3]
        host = {"family": r[4]}
        if r[5]:
            host["genus"] = r[5]
        if r[6]:
            host["species"] = r[6]
        if r[7]:
            host["plant_host"] = r[7]
        by_species[key]["hosts"].append(host)

    output = {
        "subfamily": subfamily,
        "species_count": len(by_species),
        "total_host_records": len(rows),
        "species": {sp: by_species[sp] for sp in sorted(by_species)}
    }
    return jsonify(output)


@app.route("/api/export-nomenclature")
def api_export_nomenclature():
    from collections import OrderedDict
    subfamily = request.args.get("subfamily", "")
    if not subfamily:
        return jsonify({"error": "subfamily parameter required"}), 400

    conn = get_db()
    cur = conn.cursor()

    # Get subfamily info
    cur.execute("SELECT name, author, year FROM subfamilies WHERE UPPER(name) = UPPER(?)", (subfamily,))
    subfam_row = cur.fetchone()
    if not subfam_row:
        conn.close()
        return jsonify({"error": f"Subfamily '{subfamily}' not found"}), 404
    subfam_author = f"{subfam_row[1]},{subfam_row[2]}" if subfam_row[1] else None

    # Get all genera in this subfamily with tribe info
    cur.execute("""
        SELECT g.id, g.name, g.subgenus, g.author, g.year, t.name as tribe_name
        FROM genera g
        LEFT JOIN tribes t ON g.tribe_id = t.id
        WHERE g.subfamily_id = (SELECT id FROM subfamilies WHERE UPPER(name) = UPPER(?))
        ORDER BY g.name
    """, (subfamily,))
    genera_rows = cur.fetchall()

    genera = OrderedDict()
    for g_id, g_name, g_subgenus, g_author, g_year, tribe_name in genera_rows:
        g_author_str = f"{g_author},{g_year}" if g_author else None

        # Genus synonyms
        cur.execute("""
            SELECT synonym_name, author, year, annotations
            FROM genus_synonyms WHERE valid_genus_id = ? ORDER BY synonym_name
        """, (g_id,))
        genus_syns = []
        for syn_name, syn_author, syn_year, syn_annot in cur.fetchall():
            syn = {"name": syn_name, "author": f"{syn_author},{syn_year}" if syn_author else None}
            syn["annotations"] = json.loads(syn_annot) if syn_annot else []
            genus_syns.append(syn)

        # Species in this genus
        cur.execute("""
            SELECT id, epithet, author, year, original_genus
            FROM species WHERE genus_id = ? AND status = 'valid'
            ORDER BY epithet
        """, (g_id,))
        species_rows = cur.fetchall()

        species_dict = OrderedDict()
        for s_id, s_epithet, s_author, s_year, s_orig_genus in species_rows:
            s_author_str = f"{s_author},{s_year}" if s_author else None

            # Species synonyms
            cur.execute("""
                SELECT synonym_epithet, author, year, original_genus, annotations
                FROM species_synonyms WHERE valid_species_id = ? ORDER BY synonym_epithet
            """, (s_id,))
            sp_syns = []
            for syn_ep, syn_a, syn_y, syn_og, syn_ann in cur.fetchall():
                sp_syn = {"epithet": syn_ep, "author": f"{syn_a},{syn_y}" if syn_a else None}
                if syn_og:
                    sp_syn["originalGenus"] = syn_og
                sp_syn["annotations"] = json.loads(syn_ann) if syn_ann else []
                sp_syns.append(sp_syn)

            # Subspecies
            cur.execute("""
                SELECT id, epithet, author, year, original_genus
                FROM subspecies WHERE species_id = ? AND status = 'valid'
                ORDER BY epithet
            """, (s_id,))
            subspp_dict = OrderedDict()
            for ss_id, ss_ep, ss_a, ss_y, ss_og in cur.fetchall():
                ss_author_str = f"{ss_a},{ss_y}" if ss_a else None

                # Subspecies synonyms
                cur.execute("""
                    SELECT synonym_epithet, author, year, original_genus, annotations
                    FROM subspecies_synonyms WHERE valid_subspecies_id = ? ORDER BY synonym_epithet
                """, (ss_id,))
                ss_syns = []
                for ssyn_ep, ssyn_a, ssyn_y, ssyn_og, ssyn_ann in cur.fetchall():
                    ss_syn = {"epithet": ssyn_ep, "author": f"{ssyn_a},{ssyn_y}" if ssyn_a else None}
                    if ssyn_og:
                        ss_syn["originalGenus"] = ssyn_og
                    ss_syn["annotations"] = json.loads(ssyn_ann) if ssyn_ann else []
                    ss_syns.append(ss_syn)

                subspp_dict[ss_ep] = {
                    "epithet": ss_ep,
                    "author": ss_author_str,
                    "originalGenus": ss_og,
                    "annotations": [],
                    "synonyms": ss_syns
                }

            species_dict[s_epithet] = {
                "epithet": s_epithet,
                "author": s_author_str,
                "originalGenus": s_orig_genus,
                "annotations": [],
                "synonyms": sp_syns,
                "subspecies": subspp_dict
            }

        g_key = f"{g_name} ({g_subgenus})" if g_subgenus else g_name
        genera[g_key] = {
            "name": g_name,
            "subgenus": g_subgenus,
            "author": g_author_str,
            "tribe": tribe_name,
            "annotations": [],
            "synonyms": genus_syns,
            "species": species_dict
        }

    conn.close()

    output = {
        "subfamily": subfam_row[0],
        "subfamilyAuthor": subfam_author,
        "genera": genera
    }
    return jsonify(output)


@app.route("/api/export-distributions")
def api_export_distributions():
    from collections import OrderedDict, defaultdict
    subfamily = request.args.get("subfamily", "")
    if not subfamily:
        return jsonify({"error": "subfamily parameter required"}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute("""
        SELECT g.name, s.epithet, s.author, s.year, s.original_genus, r.name as region
        FROM distributions d
        JOIN species s ON d.species_id = s.id
        JOIN genera g ON s.genus_id = g.id
        JOIN subfamilies subfam ON g.subfamily_id = subfam.id
        JOIN regions r ON d.region_id = r.id
        WHERE UPPER(subfam.name) = UPPER(?)
        ORDER BY g.name, r.name, s.epithet
    """, (subfamily,))

    rows = cur.fetchall()
    conn.close()

    # Group by genus -> region -> species list
    by_genus = defaultdict(lambda: defaultdict(list))
    for g_name, s_ep, s_author, s_year, s_orig, region in rows:
        if s_orig:
            sp_str = f"{g_name} {s_ep} ({s_author},{s_year}) ({s_orig})"
        else:
            sp_str = f"{g_name} {s_ep} {s_author},{s_year}"
        by_genus[g_name][region].append(sp_str)

    output = OrderedDict()
    for g_name in sorted(by_genus):
        regions = by_genus[g_name]
        state_diversity = []
        for region in sorted(regions):
            sp_list = sorted(set(regions[region]))
            state_diversity.append({
                "name": region,
                "density": len(sp_list),
                "species": sp_list
            })
        output[g_name] = {
            "genus": g_name,
            "stateDiversity": state_diversity
        }

    return jsonify(output)


# ============== Region Management Routes ==============

@app.route("/manage-regions")
def manage_regions():
    return render_template_string(MANAGE_REGIONS_TEMPLATE)


@app.route("/api/admin/region-stats")
def api_region_stats():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM regions")
    total = cur.fetchone()[0]
    cur.execute("SELECT region_type, COUNT(*) FROM regions GROUP BY region_type")
    by_type_raw = cur.fetchall()
    by_type = {"country": 0, "subdivision": 0, "unknown": 0}
    for row in by_type_raw:
        rtype = row[0] or "unknown"
        by_type[rtype] = by_type.get(rtype, 0) + row[1]
    cur.execute("SELECT COUNT(*) FROM regions WHERE parent_region_id IS NOT NULL")
    with_parent = cur.fetchone()[0]
    conn.close()
    return jsonify({"total": total, "by_type": by_type, "with_parent": with_parent})


@app.route("/api/admin/fix-region-hierarchy", methods=["POST"])
def api_fix_region_hierarchy():
    conn = get_db()
    cur = conn.cursor()
    updated = 0

    # Load all region names -> id for lookup
    cur.execute("SELECT id, name FROM regions")
    all_regions = {row[1]: row[0] for row in cur.fetchall()}

    for name, region_id in all_regions.items():
        if "-" in name:
            # Split on first dash only
            left, _ = name.split("-", 1)
            parent_id = all_regions.get(left)
            if parent_id:
                cur.execute(
                    "UPDATE regions SET parent_region_id=?, region_type='subdivision' WHERE id=?",
                    (parent_id, region_id)
                )
                updated += 1
            else:
                # Parent country not in DB — still mark as subdivision
                cur.execute(
                    "UPDATE regions SET region_type='subdivision' WHERE id=? AND (region_type IS NULL OR region_type='unknown')",
                    (region_id,)
                )
        else:
            # No dash — mark as country if type not already set
            cur.execute(
                "UPDATE regions SET region_type='country' WHERE id=? AND (region_type IS NULL OR region_type='unknown')",
                (region_id,)
            )

    conn.commit()
    conn.close()
    return jsonify({"updated": updated})


@app.route("/api/admin/orphan-regions")
def api_orphan_regions():
    conn = get_db()
    cur = conn.cursor()

    # Fetch all regions
    cur.execute("SELECT id, name FROM regions")
    all_regions = cur.fetchall()

    # Build a mapping: subdivision_part (the Y in X-Y) -> list of (id, full_name) for canonical regions
    subdivision_map = {}
    for row in all_regions:
        name = row[1]
        if "-" in name:
            _, part = name.split("-", 1)
            if part not in subdivision_map:
                subdivision_map[part] = []
            subdivision_map[part].append({"id": row[0], "name": name})

    # Find orphans: regions whose full name appears as a subdivision part
    orphans = []
    for row in all_regions:
        region_id = row[0]
        name = row[1]
        if "-" not in name and name in subdivision_map:
            cur.execute("SELECT COUNT(*) FROM distributions WHERE region_id=?", (region_id,))
            dist_count = cur.fetchone()[0]
            orphans.append({
                "orphan_id": region_id,
                "name": name,
                "dist_count": dist_count,
                "canonical": subdivision_map[name]
            })

    conn.close()
    return jsonify({"orphans": orphans})


@app.route("/api/admin/merge-region", methods=["POST"])
def api_merge_region():
    data = request.json
    orphan_id = data.get("orphan_id")
    canonical_id = data.get("canonical_id")
    if not orphan_id or not canonical_id:
        return jsonify({"error": "orphan_id and canonical_id required"}), 400

    conn = get_db()
    cur = conn.cursor()
    cur.execute("UPDATE distributions SET region_id=? WHERE region_id=?", (canonical_id, orphan_id))
    moved = cur.rowcount
    cur.execute("DELETE FROM regions WHERE id=?", (orphan_id,))
    conn.commit()
    conn.close()
    return jsonify({"moved": moved, "deleted": orphan_id})


if __name__ == "__main__":
    print("Starting Ichneumonidae DB Admin...")
    print(f"Database: {DB_PATH}")
    print("Open http://localhost:5000 in your browser")
    app.run(debug=True, port=5000)
