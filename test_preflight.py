"""Offline unittest suite for Customs Entry Preflight.

Covers core engine math/logic, ISO 6346 check digits, UN/LOCODEs, Incoterms 2020,
US post-de minimis Entry Type 11 vs 01 classification, FastAPI REST endpoints,
discovery routes, x402 gating, MCP JSON-RPC 2.0 stdio protocol, and OpenAPI sync.
Zero network calls.
"""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

import api
import mcp_server
from preflight import (
    _compute_iso6346_check_digit,
    classify_us_entry_type,
    reconcile_shipment_docs,
    validate_trade_identifiers,
)


def _sample_clean_docs() -> tuple[dict, dict, dict]:
    invoice = {
        "invoice_number": "INV-2026-1001",
        "currency": "USD",
        "origin_country": "VN",
        "incoterm": "FOB",
        "package_count": 4,
        "total_value": "640.00",
        "gross_weight_kg": "24.500",
        "net_weight_kg": "21.000",
        "items": [
            {
                "sku": "CASE-ALU-01",
                "description": "Machined aluminum enclosure",
                "qty": 40,
                "unit_price": "12.50",
                "line_total": "500.00",
                "gross_weight_kg": "18.500",
                "hts_code": "7616.99.5190",
            },
            {
                "sku": "GASKET-SIL-02",
                "description": "Silicone seal gasket",
                "qty": 100,
                "unit_price": "1.40",
                "line_total": "140.00",
                "gross_weight_kg": "6.000",
                "hts_code": "4016935050",
            },
        ],
    }
    packing_list = {
        "currency": "USD",
        "origin_country": "VN",
        "incoterm": "FOB",
        "package_count": 4,
        "gross_weight_kg": "24.500",
        "net_weight_kg": "21.000",
        "items": [
            {"sku": "CASE-ALU-01", "qty": 40, "gross_weight_kg": "18.500", "hts_code": "7616.99.5190"},
            {"sku": "GASKET-SIL-02", "qty": 100, "gross_weight_kg": "6.000", "hts_code": "4016.93.5050"},
        ],
    }
    bol = {
        "bol_number": "BOL-VNUS-8821",
        "currency": "USD",
        "origin_country": "VN",
        "incoterm": "FOB",
        "package_count": 4,
        "total_value": "640.00",
        "gross_weight_kg": "24.500",
        "items": [
            {"sku": "CASE-ALU-01", "qty": 40, "gross_weight_kg": "18.500"},
            {"sku": "GASKET-SIL-02", "qty": 100, "gross_weight_kg": "6.000"},
        ],
    }
    return invoice, packing_list, bol


class TestReconcileShipmentDocs(unittest.TestCase):
    def test_clean_reconciliation_passes(self) -> None:
        inv, pl, bol = _sample_clean_docs()
        result = reconcile_shipment_docs(inv, pl, bol)
        self.assertEqual(result["status"], "PASS")
        self.assertTrue(result["is_reconciled"])
        self.assertEqual(result["discrepancy_count"], 0)
        self.assertEqual(result["totals"]["invoice"]["total_value"], "640.00")
        self.assertEqual(result["totals"]["invoice"]["total_qty"], "140")
        self.assertEqual(result["totals"]["bol"]["gross_weight_kg"], "24.500")

    def test_exact_decimal_math_no_float_drift(self) -> None:
        inv = {
            "currency": "USD",
            "total_value": "0.30",
            "items": [
                {"sku": "A", "qty": 1, "unit_price": "0.10", "line_total": "0.10", "hts_code": "8542310000"},
                {"sku": "B", "qty": 1, "unit_price": "0.20", "line_total": "0.20", "hts_code": "8542310000"},
            ],
        }
        pl = {"currency": "USD", "items": [{"sku": "A", "qty": 1}, {"sku": "B", "qty": 1}]}
        bol = {"currency": "USD", "total_value": "0.30", "items": [{"sku": "A", "qty": 1}, {"sku": "B", "qty": 1}]}
        res = reconcile_shipment_docs(inv, pl, bol)
        self.assertEqual(res["status"], "PASS")
        self.assertEqual(res["totals"]["invoice"]["total_value"], "0.30")

    def test_detects_qty_weight_value_currency_and_hts_diffs(self) -> None:
        inv, pl, bol = _sample_clean_docs()
        inv["total_value"] = "650.00"  # internal sum is 640.00
        inv["items"][0]["hts_code"] = "7616.99"  # truncated 6-digit HS
        pl["currency"] = "EUR"
        pl["package_count"] = 5
        pl["items"][0]["qty"] = 38
        bol["gross_weight_kg"] = "27.250"
        bol["items"][1]["hts_code"] = "4016939999"

        res = reconcile_shipment_docs(inv, pl, bol)
        self.assertEqual(res["status"], "FAIL")
        self.assertFalse(res["is_reconciled"])
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("DOC_INTERNAL_VALUE_MISMATCH", codes)
        self.assertIn("HTS_TRUNCATED", codes)
        self.assertIn("CURRENCY_MISMATCH", codes)
        self.assertIn("PACKAGE_COUNT_MISMATCH", codes)
        self.assertIn("QTY_MISMATCH", codes)
        self.assertIn("TOTAL_GROSS_WEIGHT_MISMATCH", codes)
        self.assertIn("HTS_CODE_MISMATCH", codes)

    def test_detects_missing_sku_and_gross_net_inversion(self) -> None:
        inv, pl, bol = _sample_clean_docs()
        inv["net_weight_kg"] = "30.000"  # > gross 24.500
        pl["items"] = [pl["items"][0]]  # missing GASKET-SIL-02
        res = reconcile_shipment_docs(inv, pl, bol)
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("GROSS_NET_WEIGHT_INVERSION", codes)
        self.assertIn("SKU_MISSING_IN_PACKING_LIST", codes)

    def test_rejects_non_dict_document(self) -> None:
        with self.assertRaises(ValueError):
            reconcile_shipment_docs("bad", {}, {})  # type: ignore[arg-type]

    def test_duplicate_sku_aggregation_and_extension_error(self) -> None:
        inv = {
            "currency": "USD",
            "total_value": "25.00",
            "items": [
                {"sku": "DUP", "qty": 2, "unit_price": "5.00", "line_total": "10.00", "hts_code": "1234567890"},
                {"sku": "DUP", "qty": 3, "unit_price": "5.00", "line_total": "15.00", "hts_code": "1234567890"},
                {"sku": "ERR", "qty": 2, "unit_price": "5.00", "line_total": "9.00", "hts_code": "BAD"},
            ],
        }
        pl = {"currency": "USD", "items": [{"sku": "DUP", "qty": 5}, {"sku": "ERR", "qty": 2}]}
        bol = {"currency": "USD", "items": []}
        res = reconcile_shipment_docs(inv, pl, bol)
        codes = {d["code"] for d in res["discrepancies"]}
        self.assertIn("DUPLICATE_SKU_AGGREGATED", codes)
        self.assertIn("LINE_EXTENSION_MISMATCH", codes)
        self.assertIn("HTS_INVALID_FORMAT", codes)


class TestValidateTradeIdentifiers(unittest.TestCase):
    def test_iso6346_known_valid_and_invalid_containers(self) -> None:
        # CSQU3054383 is the canonical ISO 6346 specification example.
        self.assertEqual(_compute_iso6346_check_digit("CSQU305438"), 3)
        res = validate_trade_identifiers(
            containers=["CSQU3054383", "CSQU3054384", "BAD123"],
            locodes=["CNSHA", "USLAX"],
            incoterm="FOB",
            origin_country="CN",
        )
        self.assertFalse(res["valid"])
        self.assertEqual(res["status"], "FAIL")
        c_map = {c["container"]: c for c in res["containers"]}
        self.assertTrue(c_map["CSQU3054383"]["valid"])
        self.assertEqual(c_map["CSQU3054383"]["expected_check_digit"], 3)
        self.assertFalse(c_map["CSQU3054384"]["valid"])
        self.assertEqual(c_map["CSQU3054384"]["expected_check_digit"], 3)
        self.assertFalse(c_map["BAD123"]["valid"])

    def test_iso6346_remainder_10_maps_to_check_digit_0(self) -> None:
        # Find a synthetic valid container whose sum % 11 == 10 so check digit becomes 0.
        found = None
        for serial in range(100000, 100050):
            base = f"ABCU{serial}"
            total = 0
            from preflight import ISO6346_CHAR_MAP
            for i, ch in enumerate(base):
                val = ISO6346_CHAR_MAP[ch] if i < 4 else int(ch)
                total += val * (2 ** i)
            if total % 11 == 10:
                found = f"{base}0"
                break
        self.assertIsNotNone(found)
        res = validate_trade_identifiers(containers=[found], incoterm="CIF", origin_country="DE")
        self.assertTrue(res["containers"][0]["valid"])
        self.assertEqual(res["containers"][0]["expected_check_digit"], 0)

    def test_unlocode_verified_unlisted_and_invalid(self) -> None:
        res = validate_trade_identifiers(
            locodes=["USLAX", "ZZQXZ", "U1LAX"],
            incoterm="DDP",
            origin_country="MX",
        )
        statuses = {x["locode"]: x["verification_status"] for x in res["locodes"]}
        self.assertEqual(statuses["USLAX"], "VERIFIED")
        self.assertEqual(statuses["ZZQXZ"], "FORMAT_VALID_UNLISTED")
        self.assertEqual(statuses["U1LAX"], "INVALID_FORMAT")
        self.assertFalse(res["valid"])

    def test_all_five_incoterms_2020_matrices(self) -> None:
        for term in ("EXW", "FOB", "CIF", "DAP", "DDP"):
            res = validate_trade_identifiers(incoterm=term, origin_country="JP")
            self.assertTrue(res["valid"])
            self.assertTrue(res["incoterm"]["matrix_available"])
            resp = res["incoterm"]["responsibilities"]
            self.assertIn("import_duties_and_taxes", resp)
            if term == "DDP":
                self.assertEqual(resp["import_duties_and_taxes"], "seller")
            else:
                self.assertEqual(resp["import_duties_and_taxes"], "buyer")
            if term == "EXW":
                self.assertEqual(resp["export_customs_clearance"], "buyer")
            else:
                self.assertEqual(resp["export_customs_clearance"], "seller")

    def test_other_icc_incoterm_and_unknown_incoterm(self) -> None:
        fca = validate_trade_identifiers(incoterm="FCA", origin_country="CA")
        self.assertTrue(fca["valid"])
        self.assertFalse(fca["incoterm"]["matrix_available"])
        self.assertTrue(any("USMCA" in n for n in fca["origin_country"]["compliance_notes"]))

        bad = validate_trade_identifiers(incoterm="XYZ", origin_country="USA")
        self.assertFalse(bad["valid"])
        self.assertFalse(bad["incoterm"]["valid"])
        self.assertFalse(bad["origin_country"]["valid_format"])


class TestClassifyUsEntryType(unittest.TestCase):
    def test_historical_de_minimis_flags_type86_suspended_and_routes_type11(self) -> None:
        res = classify_us_entry_type(
            value_usd="640.00",
            items=[{"sku": "S1", "hts_code": "7616.99.5190"}],
            pga_flags=[],
        )
        self.assertEqual(res["recommended_entry_type"], "11")
        self.assertFalse(res["requires_formal_entry"])
        self.assertEqual(res["type_86_status"], "SUSPENDED")
        self.assertFalse(res["type_86_eligible"])
        self.assertTrue(res["was_historically_de_minimis"])
        self.assertIn("TYPE_86_SUSPENDED", res["flags"])
        self.assertIn("HISTORICAL_DE_MINIMIS_BAND", res["flags"])
        self.assertEqual(res["hts_validation_summary"]["valid_10_digit"], 1)

    def test_boundary_2500_is_type11_and_2500_01_is_type01(self) -> None:
        at_cap = classify_us_entry_type("2500.00", items=[{"sku": "A", "hts_code": "8542310000"}])
        over_cap = classify_us_entry_type("2500.01", items=[{"sku": "A", "hts_code": "8542310000"}])
        self.assertEqual(at_cap["recommended_entry_type"], "11")
        self.assertEqual(over_cap["recommended_entry_type"], "01")
        self.assertTrue(over_cap["requires_formal_entry"])

    def test_pga_flag_forces_type01_even_under_2500(self) -> None:
        res = classify_us_entry_type(
            value_usd="150.00",
            items=[{"sku": "MED-1", "hts_code": "9018908000"}],
            pga_flags=["FDA", "AD_CVD"],
        )
        self.assertEqual(res["recommended_entry_type"], "01")
        self.assertTrue(res["requires_formal_entry"])
        self.assertIn("PGA_REGULATED", res["flags"])
        self.assertIn("AD_CVD_ENTRY_TYPE_03_REVIEW", res["flags"])
        codes = [p["code"] for p in res["pga_agencies_triggered"]]
        self.assertEqual(codes, ["AD_CVD", "FDA"])

    def test_warns_on_missing_and_truncated_hts10(self) -> None:
        res = classify_us_entry_type(
            value_usd="400.00",
            items=[
                {"sku": "NO-HTS"},
                {"sku": "SHORT-HTS", "hts_code": "847130"},
                {"sku": "BAD-HTS", "hts_code": "8471-ABC"},
            ],
        )
        self.assertEqual(res["recommended_entry_type"], "11")
        summary = res["hts_validation_summary"]
        self.assertEqual(summary["valid_10_digit"], 0)
        self.assertEqual(summary["missing"], 1)
        self.assertEqual(summary["invalid_or_truncated"], 2)
        self.assertIn("HTS_10_INCOMPLETE", res["flags"])

    def test_rejects_negative_or_invalid_value(self) -> None:
        with self.assertRaises(ValueError):
            classify_us_entry_type("-10.00")
        with self.assertRaises(ValueError):
            classify_us_entry_type("not-a-number")


class TestApiAndDiscoveryAndX402(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(api.app)

    def test_health_and_discovery_endpoints(self) -> None:
        self.assertEqual(self.client.get("/health").json()["status"], "ok")
        self.assertEqual(self.client.get("/v1/health").json()["status"], "ok")
        self.assertIn("Customs Entry Preflight", self.client.get("/llms.txt").text)
        self.assertIn("/llms.txt", self.client.get("/robots.txt").text)

        card_v1 = self.client.get("/.well-known/agent-card.json").json()
        self.assertEqual(card_v1["name"], "Customs Entry Preflight")
        self.assertEqual(len(card_v1["skills"]), 3)

        card_v03 = self.client.get("/.well-known/agent.json").json()
        self.assertEqual(card_v03["protocolVersion"], "0.3.0")
        self.assertEqual(len(card_v03["skills"]), 3)

    def test_core_endpoints_and_metrics(self) -> None:
        inv, pl, bol = _sample_clean_docs()
        r_rec = self.client.post("/v1/reconcile", json={"invoice": inv, "packing_list": pl, "bol": bol})
        self.assertEqual(r_rec.status_code, 200)
        self.assertEqual(r_rec.json()["status"], "PASS")

        r_ids = self.client.post(
            "/v1/validate-ids",
            json={"containers": ["CSQU3054383"], "locodes": ["CNSHA", "USLAX"], "incoterm": "FOB", "origin_country": "CN"},
        )
        self.assertEqual(r_ids.status_code, 200)
        self.assertTrue(r_ids.json()["valid"])

        r_cls = self.client.post(
            "/v1/classify-entry",
            json={"value_usd": "640.00", "items": [{"sku": "CASE-ALU-01", "hts_code": "7616.99.5190"}], "pga_flags": []},
        )
        self.assertEqual(r_cls.status_code, 200)
        self.assertEqual(r_cls.json()["recommended_entry_type"], "11")

        r_bad = self.client.post("/v1/classify-entry", json={"value_usd": -5})
        self.assertEqual(r_bad.status_code, 400)

        metrics = self.client.get("/v1/metrics").json()
        self.assertGreaterEqual(metrics["reconciliations"], 1)
        self.assertGreaterEqual(metrics["id_validations"], 1)
        self.assertGreaterEqual(metrics["entry_classifications"], 1)
        self.assertGreaterEqual(metrics["type_11_routed"], 1)
        self.assertGreaterEqual(metrics["type_86_suspended_flagged"], 1)

    def test_x402_gate_and_public_bypass(self) -> None:
        env = {"X402_ENABLED": "true", "X402_TEST_TOKEN": "tok_test_valid"}
        with mock.patch.dict(os.environ, env, clear=False):
            # Discovery endpoints stay public
            self.assertEqual(self.client.get("/health").status_code, 200)
            self.assertEqual(self.client.get("/v1/health").status_code, 200)
            self.assertEqual(self.client.get("/llms.txt").status_code, 200)
            self.assertEqual(self.client.get("/.well-known/agent-card.json").status_code, 200)

            # Protected endpoint returns 402 without token
            r402 = self.client.post("/v1/classify-entry", json={"value_usd": "100"})
            self.assertEqual(r402.status_code, 402)
            self.assertEqual(r402.json()["error"], "payment_required")

            # Valid token succeeds
            r200 = self.client.post(
                "/v1/classify-entry",
                json={"value_usd": "100"},
                headers={"X-PAYMENT": "tok_test_valid"},
            )
            self.assertEqual(r200.status_code, 200)

    def test_openapi_json_in_sync(self) -> None:
        openapi_path = Path(__file__).resolve().parent / "openapi.json"
        self.assertTrue(openapi_path.exists(), "repo/openapi.json must exist")
        on_disk = json.loads(openapi_path.read_text(encoding="utf-8"))
        live = api.app.openapi()
        self.assertEqual(sorted(on_disk["paths"].keys()), sorted(live["paths"].keys()))


class TestMcpServer(unittest.TestCase):
    def test_initialize_ping_and_tools_list(self) -> None:
        init = mcp_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init["result"]["serverInfo"]["name"], "customs-entry-preflight")

        ping = mcp_server.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(ping["result"], {})

        tools = mcp_server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        names = [t["name"] for t in tools["result"]["tools"]]
        self.assertEqual(
            names,
            ["reconcile_shipment_docs", "validate_trade_identifiers", "classify_us_entry_type"],
        )

    def test_call_all_three_tools_and_error_paths(self) -> None:
        inv, pl, bol = _sample_clean_docs()
        r1 = mcp_server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 10,
                "method": "tools/call",
                "params": {"name": "reconcile_shipment_docs", "arguments": {"invoice": inv, "packing_list": pl, "bol": bol}},
            }
        )
        self.assertFalse(r1["result"]["isError"])
        self.assertEqual(json.loads(r1["result"]["content"][0]["text"])["status"], "PASS")

        r2 = mcp_server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {
                    "name": "validate_trade_identifiers",
                    "arguments": {"containers": ["CSQU3054383"], "locodes": ["USLAX"], "incoterm": "CIF", "origin_country": "VN"},
                },
            }
        )
        self.assertFalse(r2["result"]["isError"])
        self.assertTrue(json.loads(r2["result"]["content"][0]["text"])["valid"])

        r3 = mcp_server.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 12,
                "method": "tools/call",
                "params": {"name": "classify_us_entry_type", "arguments": {"value_usd": "500.00", "items": [{"sku": "A", "hts_code": "7616995190"}]}},
            }
        )
        self.assertFalse(r3["result"]["isError"])
        self.assertEqual(json.loads(r3["result"]["content"][0]["text"])["recommended_entry_type"], "11")

        r_unk = mcp_server.handle_message(
            {"jsonrpc": "2.0", "id": 13, "method": "tools/call", "params": {"name": "nope", "arguments": {}}}
        )
        self.assertTrue(r_unk["result"]["isError"])

        r_method = mcp_server.handle_message({"jsonrpc": "2.0", "id": 14, "method": "unknown/method"})
        self.assertEqual(r_method["error"]["code"], -32601)

        # Notification without id returns None
        self.assertIsNone(mcp_server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))


if __name__ == "__main__":
    unittest.main()
