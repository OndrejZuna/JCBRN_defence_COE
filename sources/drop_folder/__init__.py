"""Drop-folder ingestion.

Reads arbitrary XLSX files the operator drops into
``sources/drop_folder/`` and produces canonical-shape JSON records the
merger can fold in alongside scraped records.

Column mapping is AI-driven because the input spreadsheets come from
many sources (NATO HFM, national agency internal trackers, ad hoc
analyst reports) whose column names never match the canonical schema.

Output: ``raw_data/ingested/<file-stem>/<row-idx>.json``, plus an
``_index.json`` per file with the Claude-produced mapping for audit.
"""
