# Local Neo4j connection settings

Place the Neo4j Aura connection `.txt` file here. Actual credential files are ignored by Git. The loader selects the newest `.txt` by modification time, or accepts an explicit `--keys` path. Credentials are never written to graph exports, dry-run reports, or logs.

Supported settings: `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`, and optional `NEO4J_DATABASE`. Nonempty settings in `DataMapping/.env` override the key file, and environment variables override both. Do not commit real credentials.
