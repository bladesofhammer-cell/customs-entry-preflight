"""FastAPI service for Customs Entry Preflight.

Deterministic REST API for US post-de minimis Entry Type 11 document
reconciliation, ISO 6346 container check-digit validation, UN/LOCODE checks,
Incoterms 2020 valuation gating, and Entry Type 11 vs Type 01 classification.
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from preflight import (
    classify_us_entry_type,
    reconcile_shipment_docs,
    validate_trade_identifiers,
)
from x402_payment import is_x402_enabled, x402_middleware

SERVICE_NAME = "customs-entry-preflight"
SERVICE_VERSION = "1.0.0"

app = FastAPI(
    title="Customs Entry Preflight API",
    version=SERVICE_VERSION,
    description=(
        "Deterministic REST API & zero-dependency MCP server for US post-de minimis "
        "customs preflight checks: Commercial Invoice / Packing List / BOL reconciliation "
        "with exact Decimal math, ISO 6346 container check-digit validation, UN/LOCODE "
        "verification, Incoterms 2020 (EXW/FOB/CIF/DAP/DDP) buyer/seller valuation matrix, "
        "and Entry Type 11 vs Type 01 classification with suspended Type 86 flagging."
    ),
)

app.middleware("http")(x402_middleware)

_metrics: dict[str, Any] = {
    "total_requests": 0,
    "reconciliations": 0,
    "id_validations": 0,
    "entry_classifications": 0,
    "discrepancies_flagged": 0,
    "invalid_containers_flagged": 0,
    "type_11_routed": 0,
    "type_01_routed": 0,
    "type_86_suspended_flagged": 0,
    "endpoint_counts": Counter(),
}


def _track(endpoint: str) -> None:
    _metrics["total_requests"] += 1
    _metrics["endpoint_counts"][endpoint] += 1


def _public_base_url(request: Request) -> str:
    configured = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if configured:
        return configured
    return str(request.base_url).rstrip("/")


def _self_skills() -> list[dict[str, Any]]:
    return [
        {
            "id": "reconcile-shipment-docs",
            "name": "Reconcile Shipment Documents",
            "description": (
                "Cross-checks Commercial Invoice, Packing List, and Bill of Lading for "
                "line-item qty/weight/value/currency/HTS-10 diffs, exact Decimal totals, "
                "and severity-coded discrepancies."
            ),
            "tags": ["customs", "trade", "invoice", "packing-list", "bol", "reconciliation"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
        {
            "id": "validate-trade-identifiers",
            "name": "Validate Trade Identifiers & Incoterms 2020",
            "description": (
                "Validates ISO 6346 container check digits, UN/LOCODE syntax and bundled "
                "major-port lookup, ISO 3166-1 alpha-2 origin country, and returns the "
                "Incoterms 2020 (EXW/FOB/CIF/DAP/DDP) buyer/seller cost responsibility matrix."
            ),
            "tags": ["iso-6346", "unlocode", "incoterms-2020", "valuation", "containers"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
        {
            "id": "classify-us-entry-type",
            "name": "Classify US CBP Entry Type (Post-de minimis)",
            "description": (
                "Flags suspended Entry Type 86 (Section 321 de minimis), routes Entry "
                "Type 11 (<= $2,500, non-PGA) vs Entry Type 01 (> $2,500 or PGA-regulated), "
                "and warns on missing/malformed 10-digit HTSUS codes."
            ),
            "tags": ["cbp", "entry-type-11", "entry-type-01", "type-86", "de-minimis", "htsus"],
            "inputModes": ["application/json"],
            "outputModes": ["application/json"],
        },
    ]


class ReconcileRequest(BaseModel):
    invoice: dict[str, Any] = Field(..., description="Commercial invoice JSON object.")
    packing_list: dict[str, Any] = Field(..., description="Packing list JSON object.")
    bol: dict[str, Any] = Field(..., description="Bill of Lading (BOL) JSON object.")


class ValidateIdsRequest(BaseModel):
    containers: list[str] = Field(default_factory=list, description="Container numbers to check via ISO 6346.")
    locodes: list[str] = Field(default_factory=list, description="UN/LOCODE strings to validate and verify.")
    incoterm: Optional[str] = Field(default=None, description="Incoterms 2020 rule (EXW, FOB, CIF, DAP, DDP).")
    origin_country: Optional[str] = Field(default=None, description="ISO 3166-1 alpha-2 origin country code.")


class ClassifyEntryRequest(BaseModel):
    value_usd: Any = Field(..., description="Declared shipment value in USD (number or decimal string).")
    items: list[dict[str, Any]] = Field(default_factory=list, description="Line items with optional HTSUS codes and PGA flags.")
    pga_flags: Any = Field(default=None, description="Optional list, dict, or comma-separated PGA/special flags (e.g. ['FDA', 'FCC']).")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME, "version": SERVICE_VERSION}


@app.get("/v1/health")
def v1_health() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME, "version": SERVICE_VERSION}


@app.get("/v1/metrics")
def v1_metrics() -> dict[str, Any]:
    return {
        "total_requests": _metrics["total_requests"],
        "reconciliations": _metrics["reconciliations"],
        "id_validations": _metrics["id_validations"],
        "entry_classifications": _metrics["entry_classifications"],
        "discrepancies_flagged": _metrics["discrepancies_flagged"],
        "invalid_containers_flagged": _metrics["invalid_containers_flagged"],
        "type_11_routed": _metrics["type_11_routed"],
        "type_01_routed": _metrics["type_01_routed"],
        "type_86_suspended_flagged": _metrics["type_86_suspended_flagged"],
        "endpoint_counts": dict(_metrics["endpoint_counts"]),
    }


@app.post("/v1/reconcile")
def v1_reconcile(payload: ReconcileRequest) -> dict[str, Any]:
    _track("/v1/reconcile")
    try:
        result = reconcile_shipment_docs(
            invoice=payload.invoice,
            packing_list=payload.packing_list,
            bol=payload.bol,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _metrics["reconciliations"] += 1
    _metrics["discrepancies_flagged"] += int(result.get("discrepancy_count", 0))
    return result


@app.post("/v1/validate-ids")
def v1_validate_ids(payload: ValidateIdsRequest) -> dict[str, Any]:
    _track("/v1/validate-ids")
    try:
        result = validate_trade_identifiers(
            containers=payload.containers,
            locodes=payload.locodes,
            incoterm=payload.incoterm,
            origin_country=payload.origin_country,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _metrics["id_validations"] += 1
    invalid_containers = sum(1 for c in result.get("containers", []) if not c.get("valid"))
    _metrics["invalid_containers_flagged"] += invalid_containers
    return result


@app.post("/v1/classify-entry")
def v1_classify_entry(payload: ClassifyEntryRequest) -> dict[str, Any]:
    _track("/v1/classify-entry")
    try:
        result = classify_us_entry_type(
            value_usd=payload.value_usd,
            items=payload.items,
            pga_flags=payload.pga_flags,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _metrics["entry_classifications"] += 1
    if result.get("recommended_entry_type") == "11":
        _metrics["type_11_routed"] += 1
    elif result.get("recommended_entry_type") == "01":
        _metrics["type_01_routed"] += 1
    if result.get("type_86_status") == "SUSPENDED":
        _metrics["type_86_suspended_flagged"] += 1
    return result


@app.get("/llms.txt", response_class=PlainTextResponse)
def llms_txt(request: Request) -> str:
    base = _public_base_url(request)
    return (
        "# Customs Entry Preflight API\n\n"
        "> Deterministic REST API & zero-dependency MCP server for US post-de minimis\n"
        "> customs preflight: invoice/packing-list/BOL reconciliation, ISO 6346 container\n"
        "> check-digit validation, UN/LOCODE verification, Incoterms 2020 cost matrix,\n"
        "> and Entry Type 11 vs Type 01 classification (flagging suspended Type 86).\n\n"
        "## Endpoints\n"
        f"- POST {base}/v1/reconcile — Reconcile Commercial Invoice, Packing List, and BOL.\n"
        f"- POST {base}/v1/validate-ids — Validate ISO 6346 containers, UN/LOCODEs, Incoterms 2020, and origin country.\n"
        f"- POST {base}/v1/classify-entry — Classify US entry type (Type 11 vs Type 01; flags suspended Type 86).\n"
        f"- GET  {base}/v1/metrics — Usage and routing counters.\n"
        f"- GET  {base}/v1/health — Health check.\n\n"
        "## Machine-Readable Discovery\n"
        f"- A2A v1.0 Card: {base}/.well-known/agent-card.json\n"
        f"- A2A v0.3 Card: {base}/.well-known/agent.json\n"
        f"- OpenAPI Spec: {base}/openapi.json\n"
        f"- Docs: {base}/docs\n"
    )


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots_txt(request: Request) -> str:
    base = _public_base_url(request)
    return (
        "User-agent: *\n"
        "Allow: /\n"
        "Allow: /llms.txt\n"
        "Allow: /.well-known/agent.json\n"
        "Allow: /.well-known/agent-card.json\n"
        "Allow: /openapi.json\n"
        "Allow: /docs\n\n"
        f"# LLM Guide: {base}/llms.txt\n"
        f"# A2A v1.0 Agent Card: {base}/.well-known/agent-card.json\n"
    )


@app.get("/.well-known/agent-card.json")
def agent_card_v1(request: Request) -> JSONResponse:
    base = _public_base_url(request)
    card: dict[str, Any] = {
        "name": "Customs Entry Preflight",
        "description": (
            "Deterministically reconciles Commercial Invoice, Packing List, and BOL documents, "
            "validates ISO 6346 container check digits, UN/LOCODEs, and Incoterms 2020 valuation "
            "matrices, and classifies US post-de minimis entries (Type 11 vs Type 01, flagging "
            "suspended Type 86)."
        ),
        "version": SERVICE_VERSION,
        "supportedInterfaces": [
            {
                "url": base,
                "protocolBinding": "HTTP+JSON",
                "protocolVersion": "1.0",
            }
        ],
        "documentationUrl": f"{base}/docs",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "securitySchemes": (
            {"x402": {"type": "apiKey", "in": "header", "name": "X-PAYMENT"}}
            if is_x402_enabled()
            else {}
        ),
        "skills": _self_skills(),
    }
    return JSONResponse(content=card)


@app.get("/.well-known/agent.json")
def agent_card_v03(request: Request) -> JSONResponse:
    base = _public_base_url(request)
    card = {
        "name": "Customs Entry Preflight",
        "description": (
            "Deterministically reconciles Commercial Invoice, Packing List, and BOL documents, "
            "validates ISO 6346 container check digits, UN/LOCODEs, and Incoterms 2020 valuation "
            "matrices, and classifies US post-de minimis entries (Type 11 vs Type 01, flagging "
            "suspended Type 86)."
        ),
        "url": base,
        "protocolVersion": "0.3.0",
        "version": SERVICE_VERSION,
        "documentationUrl": f"{base}/docs",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "authentication": {
            "schemes": ["x402"] if is_x402_enabled() else ["none"],
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": _self_skills(),
    }
    return JSONResponse(content=card)
