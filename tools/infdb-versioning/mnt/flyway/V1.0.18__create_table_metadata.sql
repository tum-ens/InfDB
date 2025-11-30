-- Create a metadata table to store information
CREATE SCHEMA IF NOT EXISTS infdb_metadata;

CREATE TABLE IF NOT EXISTS infdb_metadata.data_hash (
    table_name TEXT PRIMARY KEY,
    data_hash TEXT,
    last_updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT infdb_metadata_data_hash_unique_table_data_hash UNIQUE (table_name, data_hash)
);

CREATE INDEX infdb_metadata_data_hash_last_updated ON infdb_metadata.data_hash (last_updated);