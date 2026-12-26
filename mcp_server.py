"""Zero-dependency pure-stdlib stdio MCP server for Customs Entry Preflight.

Speaks JSON-RPC 2.0 over stdin/stdout so Claude Desktop, Cursor, Antigravity,
Glama, and other MCP clients can reconcile customs documents, validate ISO 6346
containers / UN/LOCODEs / Incoterms 2020, and classify US Entry Type 11 vs
Type 01 with zero external dependencies and zero LLM calls.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

from preflight import (
    classify_us_entry_type,
    reconcile_shipment_docs,
    validate_trade_identifiers,
)

SERVER_NAME = "customs-entry-preflight"
SERVER_VERSION = "1.0.0"
PROTOCOL_VERSION = "2024-11-05"

TOOLS = [
    {
        "name": "reconcile_shipment_docs",
        "description": (
            "Cross-check Commercial Invoice, Packing List, and Bill of Lading for line-item "
            "quantity, weight, value, currency, and 10-digit HTSUS diffs using exact Decimal math."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["invoice", "packing_list", "bol"],
            "properties": {
                "invoice": {"type": "object", "description": "Commercial invoice document JSON."},
                "packing_list": {"type": "object", "description": "Packing list document JSON."},
                "bol": {"type": "object", "description": "Bill of Lading (BOL) document JSON."},
            },
        },
    },
    {
        "name": "validate_trade_identifiers",
        "description": (
            "Validate ISO 6346 container check digits, UN/LOCODE syntax and bundled major-port "
            "directory, ISO 3166-1 alpha-2 origin country, and return the Incoterms 2020 "
            "(EXW/FOB/CIF/DAP/DDP) buyer/seller cost responsibility matrix."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "containers": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Container IDs to validate via ISO 6346.",
                },
                "locodes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "UN/LOCODEs to validate and check against bundled directory.",
                },
                "incoterm": {
                    "type": "string",
                    "description": "Incoterms 2020 rule (EXW, FOB, CIF, DAP, DDP).",
                },
                "origin_country": {
                    "type": "string",
                    "description": "ISO 3166-1 alpha-2 origin country code.",
                },
            },
        },
    },
    {
        "name": "classify_us_entry_type",
        "description": (
            "Flag suspended US Entry Type 86 (Section 321 de minimis), route Entry Type 11 "
            "(<= $2,500, non-PGA) vs Entry Type 01 (> $2,500 or PGA-regulated), and warn on "
            "missing or invalid 10-digit HTSUS codes."
        ),
        "inputSchema": {
            "type": "object",
            "required": ["value_usd"],
            "properties": {
                "value_usd": {
                    "description": "Declared shipment value in USD (number or decimal string).",
                },
                "items": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "Shipment line items with optional hts_code and pga_flags.",
                },
                "pga_flags": {
                    "description": "Optional list, object, or comma-separated string of PGA/special flags.",
                },
            },
        },
    },
]


def _call_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "reconcile_shipment_docs":
        return reconcile_shipment_docs(
            invoice=args.get("invoice") if args.get("invoice") is not None else {},
            packing_list=args.get("packing_list") if args.get("packing_list") is not None else {},
            bol=args.get("bol") if args.get("bol") is not None else {},
        )
    if name == "validate_trade_identifiers":
        return validate_trade_identifiers(
            containers=args.get("containers") or [],
            locodes=args.get("locodes") or [],
            incoterm=args.get("incoterm"),
            origin_country=args.get("origin_country"),
        )
    if name == "classify_us_entry_type":
        if "value_usd" not in args:
            raise ValueError("Missing required argument: value_usd")
        return classify_us_entry_type(
            value_usd=args.get("value_usd"),
            items=args.get("items") or [],
            pga_flags=args.get("pga_flags"),
        )
    raise ValueError(f"Unknown tool: {name}")


def handle_message(msg: dict[str, Any]) -> Optional[dict[str, Any]]:
    method = msg.get("method")
    msg_id = msg.get("id")
    params = msg.get("params") or {}

    if msg_id is None:
        return None

    try:
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                },
            }
        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
        if method == "tools/call":
            tool_name = str(params.get("name", ""))
            args = params.get("arguments") or {}
            try:
                data = _call_tool(tool_name, args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, indent=2)}],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps({"error": str(exc)})}],
                        "isError": True,
                    },
                }
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }
    except Exception as exc:
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32603, "message": str(exc)},
        }


def main() -> None:
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
            continue

        resp = handle_message(msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
