# Customs Entry Preflight

Deterministic REST API and zero-dependency stdio MCP server for US post-*de minimis* customs preflight checks.

- **Source:** https://github.com/bladesofhammer-cell/customs-entry-preflight
- **Live Sample CDN JSON Feed:** https://bladesofhammer-cell.github.io/feeds/customs-entry-preflight.json
- **Unified Hub (19 deterministic tools):** https://bladesofhammer-cell.github.io/
- **Product Catalog:** https://bladesofhammer-cell.github.io/catalog/
- **Local MCP Entry:** `python mcp_server.py` (zero-dependency stdio; self-host REST API via `Dockerfile`)
- **License:** MIT

Zero LLM calls are used inside the preflight engine. All reconciliation arithmetic uses exact `decimal.Decimal` math, container checks run the real ISO 6346 modulo-11 algorithm, and US entry routing flags suspended Entry Type 86 (*de minimis*) deterministically.

## Capabilities

- **Document Reconciliation (`reconcile_shipment_docs`):** Cross-checks Commercial Invoice, Packing List, and Bill of Lading (BOL) for line-item quantities, weights, unit/extended values, currency consistency, package counts, origin country, Incoterms, and 10-digit HTSUS code formatting with severity-coded discrepancies (`CRITICAL`, `HIGH`, `MEDIUM`, `LOW`).
- **Trade Identifier & Incoterms 2020 Gate (`validate_trade_identifiers`):**
  - Real **ISO 6346** container check-digit calculation (11-character owner/category/serial/check digit, skipping multiples of 11).
  - **UN/LOCODE** syntax validation plus bundled directory lookup of major global seaports, airports, and inland hubs.
  - **Incoterms 2020** (`EXW`, `FOB`, `CIF`, `DAP`, `DDP`) buyer/seller cost responsibility matrix and US CBP Transaction Value adjustment notes.
  - **ISO 3166-1 alpha-2** origin country validation with post-*de minimis* / USMCA advisories.
- **US Post-*de minimis* Entry Classifier (`classify_us_entry_type`):** Explicitly flags suspended Entry Type 86 (Section 321 *de minimis*), routes **Entry Type 11 (Informal, <= $2,500.00, non-PGA)** vs **Entry Type 01 (Formal, > $2,500.00 or PGA-regulated)**, and warns on missing, truncated, or invalid 10-digit HTSUS codes.

## REST API Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/health` | Service health check |
| `GET` | `/v1/health` | Versioned health check |
| `GET` | `/v1/metrics` | Counters (`reconciliations`, `id_validations`, `entry_classifications`, `discrepancies_flagged`, `invalid_containers_flagged`, `type_11_routed`, `type_01_routed`, `type_86_suspended_flagged`) |
| `POST` | `/v1/reconcile` | Body: `{"invoice": {...}, "packing_list": {...}, "bol": {...}}` |
| `POST` | `/v1/validate-ids` | Body: `{"containers": [...], "locodes": [...], "incoterm": "FOB", "origin_country": "CN"}` |
| `POST` | `/v1/classify-entry` | Body: `{"value_usd": "640.00", "items": [...], "pga_flags": []}` |
| `GET` | `/llms.txt` | Plain-text LLM/agent guide |
| `GET` | `/robots.txt` | Crawler rules pointing to discovery endpoints |
| `GET` | `/.well-known/agent-card.json` | A2A v1.0 Agent Card |
| `GET` | `/.well-known/agent.json` | A2A v0.3 Agent Card |

## Quickstart (Local)

```bash
pip install -r requirements.txt
uvicorn api:app --host 0.0.0.0 --port 8000
```

Interactive OpenAPI documentation is available at `http://localhost:8000/docs`.

## MCP Server (Zero External Dependencies)

`mcp_server.py` uses only the Python standard library and speaks JSON-RPC 2.0 over stdio.

Example MCP client config:

```json
{
  "mcpServers": {
    "customs-entry-preflight": {
      "command": "python",
      "args": ["mcp_server.py"]
    }
  }
}
```

Exposed tools:
- `reconcile_shipment_docs`
- `validate_trade_identifiers`
- `classify_us_entry_type`

## Running with Docker

```bash
docker build -t customs-entry-preflight .
docker run -p 8000:8000 customs-entry-preflight
```

## Optional x402 Payment Gate

x402 gating is **disabled by default** (`X402_ENABLED=false`). When enabled, `/v1/*` endpoints require a valid `X-PAYMENT` header (or `x402_token` query parameter), while discovery paths (`/health`, `/v1/health`, `/llms.txt`, `/robots.txt`, `/.well-known/agent-card.json`, `/.well-known/agent.json`, `/docs`, `/openapi.json`) always remain public.

See `.env.example` for supported environment variables.

## Tests

```bash
python -m unittest discover -s . -v
```
