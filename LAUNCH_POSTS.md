# Launch Post Drafts — Customs Entry Preflight

Straightforward, no-hype drafts. Verify live deployment links before posting.

---

## 1. Show HN

**Title:** Show HN: Customs Entry Preflight – Post-de minimis Entry Type 11, ISO 6346, and Incoterms 2020 API + MCP server

**Body:**

I built a small, deterministic REST API and zero-dependency stdio MCP server for pre-entry customs checks—the kind of arithmetic and identifier validation that breaks quietly in spreadsheets and definitely shouldn't be guessed by an LLM.

What it does:
- Reconciles Commercial Invoice, Packing List, and Bill of Lading (qty, weight, unit/extended value, currency, package count, origin, and 10-digit HTSUS formatting) using exact `Decimal` math and severity-coded diffs.
- Validates ISO 6346 container check digits (modulo 11 with multiples of 11 skipped), UN/LOCODE syntax + a bundled sample directory of major global hubs, ISO 3166-1 alpha-2 origin codes, and Incoterms 2020 (`EXW`/`FOB`/`CIF`/`DAP`/`DDP`) buyer/seller cost responsibility matrices.
- Classifies US post-*de minimis* entry routing: flags suspended Entry Type 86 (Section 321), routes Entry Type 11 (`<= $2,500`, non-PGA) vs Entry Type 01 (`> $2,500` or PGA-regulated), and warns on missing/truncated 10-digit HTSUS codes.

No LLMs or paid external APIs in the engine. Core is 100% Python stdlib; MIT licensed.

GitHub: https://github.com/bladesofhammer-cell/customs-entry-preflight
API docs: https://customs-entry-preflight.onrender.com/docs

Limitations: it's a preflight gate, not an ACE ABI transmitter or live tariff rate engine. If you handle US imports day to day, which pre-entry document discrepancies or PGA triggers bite you most often?

---

## 2. r/logistics / r/supplychain

**Title:** Open-source US post-de minimis customs preflight tool (doc reconciliation, ISO 6346, Incoterms 2020, Entry Type 11 vs 01)

**Body:**

Sharing an MIT-licensed utility for teams adjusting workflows away from suspended Entry Type 86 (*de minimis*) to Entry Type 11 / Type 01.

Exposes three deterministic functions as both a FastAPI REST service and a zero-dependency MCP server:
1. `reconcile_shipment_docs` — Invoice / Packing List / BOL line-item and total checks with exact `Decimal` math
2. `validate_trade_identifiers` — ISO 6346 container check digit, UN/LOCODE check, Incoterms 2020 (`EXW`/`FOB`/`CIF`/`DAP`/`DDP`) matrix, and origin country advisory
3. `classify_us_entry_type` — flags suspended Type 86, routes Type 11 vs Type 01, checks 10-digit HTSUS format

Repo: https://github.com/bladesofhammer-cell/customs-entry-preflight
Docs: https://customs-entry-preflight.onrender.com/docs

Hosted on Render free tier so cold starts take a few seconds, or run it locally via Docker / Python.

---

## 3. r/MCP

**Title:** customs-entry-preflight: zero-dependency stdio MCP server for trade doc reconciliation, ISO 6346, and Entry Type 11 routing

**Body:**

Built a pure-stdlib JSON-RPC 2.0 MCP server (`mcp_server.py`) so ops/trade agents can delegate deterministic customs math instead of eyeballing invoices or computing ISO 6346 check digits in prose.

Tools exposed:
- `reconcile_shipment_docs`
- `validate_trade_identifiers`
- `classify_us_entry_type`

Also includes a FastAPI wrapper, Dockerfile, `glama.json`, OpenAPI spec, and A2A agent cards (`/.well-known/agent-card.json` and `/.well-known/agent.json`).

GitHub (MIT): https://github.com/bladesofhammer-cell/customs-entry-preflight
