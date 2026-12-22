"""Schema migration v006: trusted MCP server identities and tool compatibility manifests."""

from __future__ import annotations

SQL_V006_MCP = """
CREATE TABLE IF NOT EXISTS mcp_servers (
    server_id TEXT PRIMARY KEY,
    transport TEXT NOT NULL,
    config_fingerprint TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    allowed_tools_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_tool_registrations (
    namespaced_name TEXT PRIMARY KEY,
    server_id TEXT NOT NULL,
    remote_name TEXT NOT NULL,
    server_config_fingerprint TEXT NOT NULL,
    definition_fingerprint TEXT NOT NULL,
    side_effect_category TEXT NOT NULL,
    version TEXT NOT NULL,
    input_schema_json TEXT NOT NULL,
    output_schema_json TEXT,
    discovered_at TEXT NOT NULL,
    registered_at TEXT NOT NULL,
    UNIQUE (server_id, remote_name),
    FOREIGN KEY (server_id) REFERENCES mcp_servers(server_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_mcp_tool_registrations_server
    ON mcp_tool_registrations(server_id);
"""
