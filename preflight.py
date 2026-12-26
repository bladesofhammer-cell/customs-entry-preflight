"""Deterministic US post-de minimis customs preflight engine.

Pure Python standard library implementation using exact ``decimal.Decimal`` math.
Zero LLM calls, zero third-party runtime dependencies, zero network calls.

Provides:
1. ``reconcile_shipment_docs(invoice, packing_list, bol)``
   Cross-checks Commercial Invoice, Packing List, and Bill of Lading for
   line-item qty/weight/value/currency/HTS-10 discrepancies and exact totals.
2. ``validate_trade_identifiers(containers, locodes, incoterm, origin_country)``
   Validates ISO 6346 container check digits, UN/LOCODE format + bundled major
   global ports/airports, ISO 3166-1 alpha-2 origin country, and returns the
   Incoterms 2020 (EXW/FOB/CIF/DAP/DDP) buyer/seller cost responsibility matrix.
3. ``classify_us_entry_type(value_usd, items, pga_flags)``
   Flags suspended Entry Type 86 (de minimis), routes Entry Type 11 (<= $2,500)
   vs Entry Type 01 (> $2,500 or PGA-regulated), and warns on missing/malformed
   10-digit HTSUS codes.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Optional

MONEY_QUANT = Decimal("0.01")
WEIGHT_QUANT = Decimal("0.001")
QTY_QUANT = Decimal("0.001")
DE_MINIMIS_THRESHOLD_USD = Decimal("800.00")
INFORMAL_ENTRY_THRESHOLD_USD = Decimal("2500.00")
ZERO = Decimal("0")

_HTS_DIGITS_RE = re.compile(r"^\d{10}$")
_HTS_ANY_DIGITS_RE = re.compile(r"^\d+$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_CONTAINER_RE = re.compile(r"^([A-Z]{3})([A-Z])(\d{6})(\d)$")
_LOCODE_RE = re.compile(r"^([A-Z]{2})([A-Z2-9]{3})$")
_ISO2_RE = re.compile(r"^[A-Z]{2}$")

# ISO 6346 letter-to-numeric mapping (multiples of 11 skipped: 11, 22, 33).
ISO6346_CHAR_MAP: dict[str, int] = {
    "A": 10, "B": 12, "C": 13, "D": 14, "E": 15, "F": 16, "G": 17, "H": 18,
    "I": 19, "J": 20, "K": 21, "L": 23, "M": 24, "N": 25, "O": 26, "P": 27,
    "Q": 28, "R": 29, "S": 30, "T": 31, "U": 32, "V": 34, "W": 35, "X": 36,
    "Y": 37, "Z": 38,
}

ISO6346_CATEGORIES: dict[str, str] = {
    "U": "Freight container",
    "J": "Detachable freight container-related equipment",
    "Z": "Trailer and chassis",
}

# Bundled sample directory of major global UN/LOCODE trade hubs (UNECE format).
# Format: code -> (location_name, country_name, primary_modes)
BUNDLED_UNLOCODES: dict[str, tuple[str, str, list[str]]] = {
    # United States
    "USLAX": ("Los Angeles", "United States", ["seaport", "airport", "rail"]),
    "USLGB": ("Long Beach", "United States", ["seaport"]),
    "USNYC": ("New York", "United States", ["seaport", "airport", "rail"]),
    "USEWR": ("Newark", "United States", ["seaport", "airport"]),
    "USSAV": ("Savannah", "United States", ["seaport", "airport", "rail"]),
    "USHOU": ("Houston", "United States", ["seaport", "airport", "rail"]),
    "USCHS": ("Charleston", "United States", ["seaport", "airport"]),
    "USSEA": ("Seattle", "United States", ["seaport", "airport", "rail"]),
    "USTIW": ("Tacoma", "United States", ["seaport"]),
    "USOAK": ("Oakland", "United States", ["seaport", "airport", "rail"]),
    "USMIA": ("Miami", "United States", ["seaport", "airport"]),
    "USORD": ("Chicago O'Hare", "United States", ["airport"]),
    "USCHI": ("Chicago", "United States", ["inland", "rail", "road"]),
    "USORF": ("Norfolk", "United States", ["seaport", "airport"]),
    "USBAL": ("Baltimore", "United States", ["seaport", "airport"]),
    "USMSY": ("New Orleans", "United States", ["seaport", "airport"]),
    "USDFW": ("Dallas/Fort Worth", "United States", ["airport", "inland"]),
    "USATL": ("Atlanta", "United States", ["airport", "inland"]),
    "USMEM": ("Memphis", "United States", ["airport", "inland", "rail"]),
    "USANC": ("Anchorage", "United States", ["seaport", "airport"]),
    "USJAX": ("Jacksonville", "United States", ["seaport", "airport"]),
    "USPHL": ("Philadelphia", "United States", ["seaport", "airport"]),
    "USBOS": ("Boston", "United States", ["seaport", "airport"]),
    "USLRD": ("Laredo", "United States", ["road", "rail", "inland"]),
    "USELP": ("El Paso", "United States", ["road", "rail", "airport"]),
    "USSAN": ("San Diego", "United States", ["seaport", "airport", "road"]),
    # China & Hong Kong
    "CNSHA": ("Shanghai", "China", ["seaport", "airport"]),
    "CNNGB": ("Ningbo", "China", ["seaport"]),
    "CNSZX": ("Shenzhen", "China", ["seaport", "airport"]),
    "CNYTN": ("Yantian", "China", ["seaport"]),
    "CNTAO": ("Qingdao", "China", ["seaport", "airport"]),
    "CNTXG": ("Tianjin", "China", ["seaport"]),
    "CNXMN": ("Xiamen", "China", ["seaport", "airport"]),
    "CNCAN": ("Guangzhou", "China", ["seaport", "airport"]),
    "CNDLC": ("Dalian", "China", ["seaport", "airport"]),
    "CNPVG": ("Shanghai Pudong", "China", ["airport"]),
    "HKHKG": ("Hong Kong", "Hong Kong", ["seaport", "airport"]),
    # East & Southeast Asia
    "TWKHH": ("Kaohsiung", "Taiwan", ["seaport", "airport"]),
    "TWTPE": ("Taipei", "Taiwan", ["airport", "inland"]),
    "KRPUS": ("Busan", "South Korea", ["seaport", "airport"]),
    "KRICN": ("Incheon", "South Korea", ["seaport", "airport"]),
    "JPTYO": ("Tokyo", "Japan", ["seaport", "airport"]),
    "JPYOK": ("Yokohama", "Japan", ["seaport"]),
    "JPOSA": ("Osaka", "Japan", ["seaport"]),
    "JPNGO": ("Nagoya", "Japan", ["seaport", "airport"]),
    "JPKOB": ("Kobe", "Japan", ["seaport"]),
    "VNSGN": ("Ho Chi Minh City", "Vietnam", ["seaport", "airport"]),
    "VNHPH": ("Haiphong", "Vietnam", ["seaport", "airport"]),
    "VNDAD": ("Da Nang", "Vietnam", ["seaport", "airport"]),
    "SGSIN": ("Singapore", "Singapore", ["seaport", "airport"]),
    "MYPKG": ("Port Klang", "Malaysia", ["seaport"]),
    "MYTPP": ("Tanjung Pelepas", "Malaysia", ["seaport"]),
    "THLCH": ("Laem Chabang", "Thailand", ["seaport"]),
    "THBKK": ("Bangkok", "Thailand", ["seaport", "airport"]),
    "IDJKT": ("Jakarta", "Indonesia", ["seaport", "airport"]),
    "PHMNL": ("Manila", "Philippines", ["seaport", "airport"]),
    "INNSA": ("Nhava Sheva (JNPT)", "India", ["seaport"]),
    "INMAA": ("Chennai", "India", ["seaport", "airport"]),
    "INMUN": ("Mundra", "India", ["seaport"]),
    "INDEL": ("New Delhi", "India", ["airport", "inland"]),
    # Europe & UK
    "NLRTM": ("Rotterdam", "Netherlands", ["seaport", "rail"]),
    "NLAMS": ("Amsterdam", "Netherlands", ["seaport", "airport"]),
    "BEANR": ("Antwerp", "Belgium", ["seaport", "rail"]),
    "DEHAM": ("Hamburg", "Germany", ["seaport", "airport", "rail"]),
    "DEBRV": ("Bremerhaven", "Germany", ["seaport"]),
    "DEFRA": ("Frankfurt", "Germany", ["airport", "inland"]),
    "GBFXT": ("Felixstowe", "United Kingdom", ["seaport"]),
    "GBSOU": ("Southampton", "United Kingdom", ["seaport", "airport"]),
    "GBLHR": ("London Heathrow", "United Kingdom", ["airport"]),
    "FRLEH": ("Le Havre", "France", ["seaport"]),
    "FRMRS": ("Marseille", "France", ["seaport", "airport"]),
    "ITGOA": ("Genoa", "Italy", ["seaport", "airport"]),
    "ESALG": ("Algeciras", "Spain", ["seaport"]),
    "ESBCN": ("Barcelona", "Spain", ["seaport", "airport"]),
    "ESVLC": ("Valencia", "Spain", ["seaport", "airport"]),
    # Americas & Middle East & Oceania
    "MXZLO": ("Manzanillo", "Mexico", ["seaport"]),
    "MXLZC": ("Lazaro Cardenas", "Mexico", ["seaport"]),
    "MXNLD": ("Nuevo Laredo", "Mexico", ["road", "rail"]),
    "MXVER": ("Veracruz", "Mexico", ["seaport", "airport"]),
    "CAVAN": ("Vancouver", "Canada", ["seaport", "airport", "rail"]),
    "CAMTR": ("Montreal", "Canada", ["seaport", "airport", "rail"]),
    "CAPRR": ("Prince Rupert", "Canada", ["seaport"]),
    "CATOR": ("Toronto", "Canada", ["airport", "inland", "rail"]),
    "BRSSZ": ("Santos", "Brazil", ["seaport"]),
    "AEJEA": ("Jebel Ali", "United Arab Emirates", ["seaport"]),
    "AEDXB": ("Dubai", "United Arab Emirates", ["airport", "seaport"]),
    "AUSYD": ("Sydney", "Australia", ["seaport", "airport"]),
    "AUMEL": ("Melbourne", "Australia", ["seaport", "airport"]),
    "PABLB": ("Balboa", "Panama", ["seaport"]),
    "CLVAP": ("Valparaiso", "Chile", ["seaport"]),
}

# ISO 3166-1 alpha-2 country names (major trading partners + broad coverage).
COUNTRY_NAMES: dict[str, str] = {
    "AE": "United Arab Emirates", "AR": "Argentina", "AT": "Austria", "AU": "Australia",
    "BD": "Bangladesh", "BE": "Belgium", "BR": "Brazil", "CA": "Canada",
    "CH": "Switzerland", "CL": "Chile", "CN": "China", "CO": "Colombia",
    "CR": "Costa Rica", "CZ": "Czechia", "DE": "Germany", "DK": "Denmark",
    "DO": "Dominican Republic", "EC": "Ecuador", "EG": "Egypt", "ES": "Spain",
    "FI": "Finland", "FR": "France", "GB": "United Kingdom", "GR": "Greece",
    "GT": "Guatemala", "HK": "Hong Kong", "HN": "Honduras", "HU": "Hungary",
    "ID": "Indonesia", "IE": "Ireland", "IL": "Israel", "IN": "India",
    "IT": "Italy", "JP": "Japan", "KE": "Kenya", "KH": "Cambodia",
    "KR": "South Korea", "LK": "Sri Lanka", "MA": "Morocco", "MX": "Mexico",
    "MY": "Malaysia", "NG": "Nigeria", "NL": "Netherlands", "NO": "Norway",
    "NZ": "New Zealand", "PA": "Panama", "PE": "Peru", "PH": "Philippines",
    "PK": "Pakistan", "PL": "Poland", "PT": "Portugal", "QA": "Qatar",
    "RO": "Romania", "SA": "Saudi Arabia", "SE": "Sweden", "SG": "Singapore",
    "SK": "Slovakia", "TH": "Thailand", "TR": "Turkey", "TW": "Taiwan",
    "UA": "Ukraine", "US": "United States", "UY": "Uruguay", "VN": "Vietnam",
    "ZA": "South Africa",
}

# Incoterms 2020 buyer/seller responsibility matrix for the 5 primary terms.
INCOTERMS_2020_MATRIX: dict[str, dict[str, Any]] = {
    "EXW": {
        "name": "Ex Works",
        "transport_modes": "any",
        "risk_transfer_point": "Seller's premises (named place of origin), when goods are made available",
        "responsibilities": {
            "export_packaging": "seller",
            "origin_loading": "buyer",
            "origin_inland_transport": "buyer",
            "export_customs_clearance": "buyer",
            "origin_terminal_handling": "buyer",
            "main_carriage_freight": "buyer",
            "cargo_insurance": "buyer",
            "destination_terminal_handling": "buyer",
            "import_customs_clearance": "buyer",
            "import_duties_and_taxes": "buyer",
            "destination_inland_delivery": "buyer",
        },
        "us_cbp_valuation_note": (
            "Declared EXW invoice value excludes origin inland freight, export clearance, "
            "and international carriage. Verify whether foreign inland freight/loading costs "
            "must be added or separately itemized for US CBP Transaction Value."
        ),
        "adjustments_to_review": [
            "origin_loading",
            "origin_inland_transport",
            "export_customs_clearance",
        ],
    },
    "FOB": {
        "name": "Free On Board",
        "transport_modes": "sea_and_inland_waterway",
        "risk_transfer_point": "On board the vessel at the named port of shipment",
        "responsibilities": {
            "export_packaging": "seller",
            "origin_loading": "seller",
            "origin_inland_transport": "seller",
            "export_customs_clearance": "seller",
            "origin_terminal_handling": "seller",
            "main_carriage_freight": "buyer",
            "cargo_insurance": "buyer",
            "destination_terminal_handling": "buyer",
            "import_customs_clearance": "buyer",
            "import_duties_and_taxes": "buyer",
            "destination_inland_delivery": "buyer",
        },
        "us_cbp_valuation_note": (
            "FOB port-of-export price typically aligns closely with US CBP Transaction Value "
            "(excludes international ocean freight, insurance, and US import duties). "
            "Confirm assists, royalties, and packing costs are included."
        ),
        "adjustments_to_review": [
            "assists_and_tooling",
            "royalties_or_license_fees",
        ],
    },
    "CIF": {
        "name": "Cost, Insurance and Freight",
        "transport_modes": "sea_and_inland_waterway",
        "risk_transfer_point": "On board the vessel at the named port of shipment",
        "responsibilities": {
            "export_packaging": "seller",
            "origin_loading": "seller",
            "origin_inland_transport": "seller",
            "export_customs_clearance": "seller",
            "origin_terminal_handling": "seller",
            "main_carriage_freight": "seller",
            "cargo_insurance": "seller",
            "destination_terminal_handling": "buyer",
            "import_customs_clearance": "buyer",
            "import_duties_and_taxes": "buyer",
            "destination_inland_delivery": "buyer",
        },
        "us_cbp_valuation_note": (
            "CIF includes international freight and minimum cargo insurance (ICC Clause C). "
            "Under US CBP Transaction Value, separately itemized actual international freight "
            "and insurance may generally be deducted from dutiable value if supported by rated docs."
        ),
        "adjustments_to_review": [
            "deduct_actual_international_freight",
            "deduct_actual_cargo_insurance",
        ],
    },
    "DAP": {
        "name": "Delivered At Place",
        "transport_modes": "any",
        "risk_transfer_point": "Named destination place, ready for unloading from arriving transport",
        "responsibilities": {
            "export_packaging": "seller",
            "origin_loading": "seller",
            "origin_inland_transport": "seller",
            "export_customs_clearance": "seller",
            "origin_terminal_handling": "seller",
            "main_carriage_freight": "seller",
            "cargo_insurance": "seller_optional",
            "destination_terminal_handling": "seller",
            "import_customs_clearance": "buyer",
            "import_duties_and_taxes": "buyer",
            "destination_inland_delivery": "seller",
        },
        "us_cbp_valuation_note": (
            "DAP includes international freight and post-importation inland delivery to the named "
            "place, but excludes US import duties. Itemize international freight and US inland "
            "delivery separately so non-dutiable charges can be deducted."
        ),
        "adjustments_to_review": [
            "deduct_actual_international_freight",
            "deduct_us_inland_delivery",
        ],
    },
    "DDP": {
        "name": "Delivered Duty Paid",
        "transport_modes": "any",
        "risk_transfer_point": "Named destination place, cleared for import and ready for unloading",
        "responsibilities": {
            "export_packaging": "seller",
            "origin_loading": "seller",
            "origin_inland_transport": "seller",
            "export_customs_clearance": "seller",
            "origin_terminal_handling": "seller",
            "main_carriage_freight": "seller",
            "cargo_insurance": "seller_optional",
            "destination_terminal_handling": "seller",
            "import_customs_clearance": "seller",
            "import_duties_and_taxes": "seller",
            "destination_inland_delivery": "seller",
        },
        "us_cbp_valuation_note": (
            "DDP includes international freight, US inland delivery, brokerage, and US import "
            "duties/taxes. To avoid paying duty on duty, itemize international freight, US inland "
            "delivery, and actual US customs duties separately on the commercial invoice."
        ),
        "adjustments_to_review": [
            "deduct_actual_international_freight",
            "deduct_us_inland_delivery",
            "deduct_us_import_duties_and_taxes",
            "verify_importer_of_record_eligibility",
        ],
    },
}

OTHER_ICC_2020_TERMS = {"FCA", "FAS", "CFR", "CPT", "CIP", "DPU"}

KNOWN_PGA_AGENCIES: dict[str, str] = {
    "FDA": "Food and Drug Administration (food, drugs, cosmetics, medical devices)",
    "USDA": "US Department of Agriculture / APHIS (plants, animals, ag products)",
    "APHIS": "Animal and Plant Health Inspection Service",
    "EPA": "Environmental Protection Agency (chemicals/TSCA, vehicles, pesticides)",
    "TSCA": "EPA Toxic Substances Control Act certification required",
    "DOT": "Department of Transportation / NHTSA (motor vehicles & parts)",
    "NHTSA": "National Highway Traffic Safety Administration",
    "CPSC": "Consumer Product Safety Commission (children's products, regulated consumer goods)",
    "FCC": "Federal Communications Commission (RF-emitting electronics)",
    "FWS": "Fish and Wildlife Service (wildlife, regulated wood/leather)",
    "TTB": "Alcohol and Tobacco Tax and Trade Bureau",
    "ATF": "Bureau of Alcohol, Tobacco, Firearms and Explosives",
    "FSIS": "USDA Food Safety and Inspection Service (meat, poultry, egg products)",
    "LACEY": "Lacey Act plant/timber declaration",
    "NOAA": "National Oceanic and Atmospheric Administration (seafood)",
    "AD_CVD": "Antidumping / Countervailing Duty order (requires formal Entry Type 03)",
    "QUOTA": "Tariff-rate or absolute quota merchandise",
}

SEVERITY_ORDER = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "LOW": 3, "INFO": 4}


def _d(value: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    if value is None or isinstance(value, bool):
        return default
    text = str(value).strip()
    if not text:
        return default
    cleaned = text.replace(",", "").lstrip("$").strip()
    try:
        return Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return default


def _q_money(val: Decimal) -> Decimal:
    return val.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def _q_weight(val: Decimal) -> Decimal:
    return val.quantize(WEIGHT_QUANT, rounding=ROUND_HALF_UP)


def _q_qty(val: Decimal) -> Decimal:
    return val.quantize(QTY_QUANT, rounding=ROUND_HALF_UP)


def _fmt_money(val: Decimal) -> str:
    return f"{_q_money(val):.2f}"


def _fmt_weight(val: Decimal) -> str:
    return f"{_q_weight(val):.3f}"


def _fmt_qty(val: Decimal) -> str:
    q = _q_qty(val)
    return format(q.normalize(), "f") if q != ZERO else "0"


def _normalize_hts(raw: Any) -> str:
    if raw is None:
        return ""
    return re.sub(r"[\s.\-]", "", str(raw).strip())


def _inspect_hts(raw: Any, label: str = "item") -> Optional[dict[str, str]]:
    """Validate 10-digit US HTSUS format; return issue dict or None if valid."""
    if raw is None or str(raw).strip() == "":
        return {
            "code": "HTS_MISSING",
            "severity": "HIGH",
            "label": label,
            "raw_value": "",
            "normalized": "",
            "message": f"Missing 10-digit HTSUS code for {label}. US CBP requires 10-digit statistical HTSUS.",
        }
    cleaned = _normalize_hts(raw)
    if _HTS_DIGITS_RE.match(cleaned):
        return None
    if _HTS_ANY_DIGITS_RE.match(cleaned) and len(cleaned) < 10:
        return {
            "code": "HTS_TRUNCATED",
            "severity": "HIGH",
            "label": label,
            "raw_value": str(raw).strip(),
            "normalized": cleaned,
            "message": (
                f"HTSUS code '{raw}' for {label} has {len(cleaned)} digits; "
                "US CBP entry filing requires a full 10-digit HTSUS code."
            ),
        }
    return {
        "code": "HTS_INVALID_FORMAT",
        "severity": "HIGH",
        "label": label,
        "raw_value": str(raw).strip(),
        "normalized": cleaned,
        "message": (
            f"HTSUS code '{raw}' for {label} is invalid; expected exactly 10 numeric digits "
            "(dots/dashes allowed for readability)."
        ),
    }


def _first_present(obj: dict[str, Any], keys: tuple[str, ...]) -> Any:
    for key in keys:
        if key in obj and obj[key] is not None:
            return obj[key]
    return None


def _normalize_doc_items(doc: dict[str, Any]) -> list[dict[str, Any]]:
    raw_items = doc.get("items") or doc.get("line_items") or []
    if not isinstance(raw_items, list):
        return []
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items, start=1):
        if not isinstance(item, dict):
            continue
        raw_sku = _first_present(item, ("sku", "part_number", "item_id", "line_id", "product_code"))
        sku = str(raw_sku).strip().upper() if raw_sku is not None and str(raw_sku).strip() else f"LINE-{idx}"
        qty = _d(_first_present(item, ("qty", "quantity", "units", "pcs")), ZERO) or ZERO
        unit_price = _d(_first_present(item, ("unit_price", "price", "unit_value")))
        line_val = _d(_first_present(item, ("line_total", "value", "total_value", "amount", "extended_value")))
        if line_val is None and unit_price is not None:
            line_val = _q_money(qty * unit_price)
        gross_w = _d(_first_present(item, ("gross_weight_kg", "weight_kg", "gross_weight", "weight")))
        net_w = _d(_first_present(item, ("net_weight_kg", "net_weight")))
        raw_hts = _first_present(item, ("hts_code", "hts", "htsus", "tariff_code", "hs_code"))
        raw_origin = _first_present(item, ("origin_country", "country_of_origin", "origin"))
        normalized.append(
            {
                "line_number": idx,
                "sku": sku,
                "description": str(item.get("description", "")).strip(),
                "qty": qty,
                "unit_price": unit_price,
                "line_value": line_val,
                "gross_weight_kg": gross_w,
                "net_weight_kg": net_w,
                "hts_raw": raw_hts,
                "hts_normalized": _normalize_hts(raw_hts),
                "origin_country": str(raw_origin).strip().upper() if raw_origin else "",
            }
        )
    return normalized


def _aggregate_doc(doc: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(doc, dict):
        raise ValueError("Each shipment document must be a JSON object.")
    items = _normalize_doc_items(doc)
    by_sku: dict[str, dict[str, Any]] = {}
    duplicate_skus: list[str] = []

    line_qty_sum = ZERO
    line_value_sum = ZERO
    line_gross_weight_sum = ZERO
    line_net_weight_sum = ZERO
    has_line_value = False
    has_line_gross_weight = False
    has_line_net_weight = False

    for item in items:
        sku = item["sku"]
        line_qty_sum += item["qty"]
        if item["line_value"] is not None:
            has_line_value = True
            line_value_sum += item["line_value"]
        if item["gross_weight_kg"] is not None:
            has_line_gross_weight = True
            line_gross_weight_sum += item["gross_weight_kg"]
        if item["net_weight_kg"] is not None:
            has_line_net_weight = True
            line_net_weight_sum += item["net_weight_kg"]

        if sku in by_sku:
            duplicate_skus.append(sku)
            existing = by_sku[sku]
            existing["qty"] += item["qty"]
            if item["line_value"] is not None:
                existing["line_value"] = (existing["line_value"] or ZERO) + item["line_value"]
            if item["gross_weight_kg"] is not None:
                existing["gross_weight_kg"] = (existing["gross_weight_kg"] or ZERO) + item["gross_weight_kg"]
            if item["net_weight_kg"] is not None:
                existing["net_weight_kg"] = (existing["net_weight_kg"] or ZERO) + item["net_weight_kg"]
            if not existing["hts_raw"] and item["hts_raw"]:
                existing["hts_raw"] = item["hts_raw"]
                existing["hts_normalized"] = item["hts_normalized"]
        else:
            by_sku[sku] = dict(item)

    raw_currency = _first_present(doc, ("currency", "currency_code"))
    currency = str(raw_currency).strip().upper() if raw_currency is not None and str(raw_currency).strip() else ""

    declared_total = _d(_first_present(doc, ("total_value", "declared_value", "invoice_total", "total")))
    declared_gross_w = _d(_first_present(doc, ("total_weight_kg", "gross_weight_kg", "total_gross_weight_kg", "gross_weight")))
    declared_net_w = _d(_first_present(doc, ("net_weight_kg", "total_net_weight_kg", "net_weight")))
    pkg_count_dec = _d(_first_present(doc, ("package_count", "carton_count", "packages", "cartons", "pieces")))
    origin_raw = _first_present(doc, ("origin_country", "country_of_origin"))
    origin = str(origin_raw).strip().upper() if origin_raw is not None and str(origin_raw).strip() else ""
    incoterm_raw = doc.get("incoterm")
    incoterm = str(incoterm_raw).strip().upper() if incoterm_raw is not None and str(incoterm_raw).strip() else ""

    return {
        "items": items,
        "by_sku": by_sku,
        "duplicate_skus": sorted(set(duplicate_skus)),
        "currency": currency,
        "origin_country": origin,
        "incoterm": incoterm,
        "package_count": int(pkg_count_dec) if pkg_count_dec is not None else None,
        "line_qty_sum": _q_qty(line_qty_sum),
        "line_value_sum": _q_money(line_value_sum) if has_line_value else None,
        "declared_total": _q_money(declared_total) if declared_total is not None else None,
        "effective_total": (
            _q_money(declared_total)
            if declared_total is not None
            else (_q_money(line_value_sum) if has_line_value else None)
        ),
        "line_gross_weight_sum": _q_weight(line_gross_weight_sum) if has_line_gross_weight else None,
        "declared_gross_weight": _q_weight(declared_gross_w) if declared_gross_w is not None else None,
        "effective_gross_weight": (
            _q_weight(declared_gross_w)
            if declared_gross_w is not None
            else (_q_weight(line_gross_weight_sum) if has_line_gross_weight else None)
        ),
        "line_net_weight_sum": _q_weight(line_net_weight_sum) if has_line_net_weight else None,
        "declared_net_weight": _q_weight(declared_net_w) if declared_net_w is not None else None,
        "effective_net_weight": (
            _q_weight(declared_net_w)
            if declared_net_w is not None
            else (_q_weight(line_net_weight_sum) if has_line_net_weight else None)
        ),
    }


def _add_issue(
    issues: list[dict[str, Any]],
    *,
    code: str,
    severity: str,
    field: str,
    message: str,
    sku: Optional[str] = None,
    invoice_value: Any = None,
    packing_list_value: Any = None,
    bol_value: Any = None,
    variance: Any = None,
) -> None:
    issues.append(
        {
            "code": code,
            "severity": severity,
            "field": field,
            "sku": sku,
            "message": message,
            "invoice_value": invoice_value,
            "packing_list_value": packing_list_value,
            "bol_value": bol_value,
            "variance": variance,
        }
    )


def reconcile_shipment_docs(
    invoice: dict[str, Any],
    packing_list: dict[str, Any],
    bol: dict[str, Any],
) -> dict[str, Any]:
    """Reconcile Commercial Invoice, Packing List, and Bill of Lading deterministically.

    Performs exact ``Decimal`` comparisons across line-item quantities, weights,
    unit/extended values, document totals, currencies, package counts, origin
    countries, and 10-digit HTSUS code formats. Returns severity-coded diffs.
    """
    inv = _aggregate_doc(invoice)
    pl = _aggregate_doc(packing_list)
    bl = _aggregate_doc(bol)

    discrepancies: list[dict[str, Any]] = []

    # 1. Duplicate SKU notes
    for doc_label, agg in (("invoice", inv), ("packing_list", pl), ("bol", bl)):
        for dup_sku in agg["duplicate_skus"]:
            _add_issue(
                discrepancies,
                code="DUPLICATE_SKU_AGGREGATED",
                severity="LOW",
                field="sku",
                sku=dup_sku,
                message=f"Duplicate SKU '{dup_sku}' found in {doc_label}; line items were aggregated for matching.",
            )

    # 2. Internal arithmetic sanity checks (line sum vs declared header total)
    for doc_label, agg in (("invoice", inv), ("packing_list", pl), ("bol", bl)):
        if agg["declared_total"] is not None and agg["line_value_sum"] is not None:
            diff = _q_money(agg["declared_total"] - agg["line_value_sum"])
            if diff != ZERO:
                _add_issue(
                    discrepancies,
                    code="DOC_INTERNAL_VALUE_MISMATCH",
                    severity="CRITICAL",
                    field="total_value",
                    message=(
                        f"{doc_label} declared total ({_fmt_money(agg['declared_total'])}) does not equal "
                        f"sum of line values ({_fmt_money(agg['line_value_sum'])}); variance {_fmt_money(diff)}."
                    ),
                    invoice_value=_fmt_money(agg["declared_total"]) if doc_label == "invoice" else None,
                    packing_list_value=_fmt_money(agg["declared_total"]) if doc_label == "packing_list" else None,
                    bol_value=_fmt_money(agg["declared_total"]) if doc_label == "bol" else None,
                    variance=_fmt_money(diff),
                )

        if agg["declared_gross_weight"] is not None and agg["line_gross_weight_sum"] is not None:
            wdiff = _q_weight(agg["declared_gross_weight"] - agg["line_gross_weight_sum"])
            if wdiff != ZERO:
                _add_issue(
                    discrepancies,
                    code="DOC_INTERNAL_WEIGHT_MISMATCH",
                    severity="MEDIUM",
                    field="gross_weight_kg",
                    message=(
                        f"{doc_label} declared gross weight ({_fmt_weight(agg['declared_gross_weight'])} kg) "
                        f"differs from sum of line weights ({_fmt_weight(agg['line_gross_weight_sum'])} kg)."
                    ),
                    variance=_fmt_weight(wdiff),
                )

        if (
            agg["effective_gross_weight"] is not None
            and agg["effective_net_weight"] is not None
            and agg["effective_gross_weight"] < agg["effective_net_weight"]
        ):
            _add_issue(
                discrepancies,
                code="GROSS_NET_WEIGHT_INVERSION",
                severity="HIGH",
                field="weight_kg",
                message=(
                    f"{doc_label} gross weight ({_fmt_weight(agg['effective_gross_weight'])} kg) "
                    f"is less than net weight ({_fmt_weight(agg['effective_net_weight'])} kg)."
                ),
            )

    # 3. Currency consistency & format
    currencies_present = {
        name: agg["currency"]
        for name, agg in (("invoice", inv), ("packing_list", pl), ("bol", bl))
        if agg["currency"]
    }
    for name, cur in currencies_present.items():
        if not _CURRENCY_RE.match(cur):
            _add_issue(
                discrepancies,
                code="INVALID_CURRENCY_CODE",
                severity="HIGH",
                field="currency",
                message=f"Invalid ISO 4217 currency code '{cur}' on {name}.",
                invoice_value=inv["currency"] or None,
                packing_list_value=pl["currency"] or None,
                bol_value=bl["currency"] or None,
            )
    if not inv["currency"]:
        _add_issue(
            discrepancies,
            code="CURRENCY_MISSING",
            severity="HIGH",
            field="currency",
            message="Commercial invoice is missing an ISO 4217 currency code.",
        )
    if len(set(currencies_present.values())) > 1:
        _add_issue(
            discrepancies,
            code="CURRENCY_MISMATCH",
            severity="CRITICAL",
            field="currency",
            message=(
                "Currency mismatch across shipping documents: "
                f"invoice={inv['currency'] or 'N/A'}, "
                f"packing_list={pl['currency'] or 'N/A'}, "
                f"bol={bl['currency'] or 'N/A'}."
            ),
            invoice_value=inv["currency"] or None,
            packing_list_value=pl["currency"] or None,
            bol_value=bl["currency"] or None,
        )

    # 4. Header origin country & incoterm consistency
    origins = {
        name: agg["origin_country"]
        for name, agg in (("invoice", inv), ("packing_list", pl), ("bol", bl))
        if agg["origin_country"]
    }
    if len(set(origins.values())) > 1:
        _add_issue(
            discrepancies,
            code="ORIGIN_COUNTRY_MISMATCH",
            severity="HIGH",
            field="origin_country",
            message=(
                "Origin country mismatch across documents: "
                f"invoice={inv['origin_country'] or 'N/A'}, "
                f"packing_list={pl['origin_country'] or 'N/A'}, "
                f"bol={bl['origin_country'] or 'N/A'}."
            ),
            invoice_value=inv["origin_country"] or None,
            packing_list_value=pl["origin_country"] or None,
            bol_value=bl["origin_country"] or None,
        )

    incoterms = {
        name: agg["incoterm"]
        for name, agg in (("invoice", inv), ("packing_list", pl), ("bol", bl))
        if agg["incoterm"]
    }
    if len(set(incoterms.values())) > 1:
        _add_issue(
            discrepancies,
            code="INCOTERM_MISMATCH",
            severity="MEDIUM",
            field="incoterm",
            message=(
                "Incoterm mismatch across documents: "
                f"invoice={inv['incoterm'] or 'N/A'}, "
                f"packing_list={pl['incoterm'] or 'N/A'}, "
                f"bol={bl['incoterm'] or 'N/A'}."
            ),
            invoice_value=inv["incoterm"] or None,
            packing_list_value=pl["incoterm"] or None,
            bol_value=bl["incoterm"] or None,
        )

    # 5. Document-level package count, weight, and total value reconciliation
    pkg_vals = [v for v in (inv["package_count"], pl["package_count"], bl["package_count"]) if v is not None]
    if len(set(pkg_vals)) > 1:
        _add_issue(
            discrepancies,
            code="PACKAGE_COUNT_MISMATCH",
            severity="HIGH",
            field="package_count",
            message=(
                "Package/carton count mismatch: "
                f"invoice={inv['package_count']}, packing_list={pl['package_count']}, bol={bl['package_count']}."
            ),
            invoice_value=inv["package_count"],
            packing_list_value=pl["package_count"],
            bol_value=bl["package_count"],
            variance=max(pkg_vals) - min(pkg_vals),
        )

    gross_vals = [
        v for v in (inv["effective_gross_weight"], pl["effective_gross_weight"], bl["effective_gross_weight"])
        if v is not None
    ]
    if len(gross_vals) >= 2 and (max(gross_vals) - min(gross_vals)) != ZERO:
        w_spread = _q_weight(max(gross_vals) - min(gross_vals))
        _add_issue(
            discrepancies,
            code="TOTAL_GROSS_WEIGHT_MISMATCH",
            severity="HIGH" if w_spread > Decimal("1.000") else "MEDIUM",
            field="gross_weight_kg",
            message=(
                "Total gross weight mismatch across documents: "
                f"invoice={_fmt_weight(inv['effective_gross_weight']) if inv['effective_gross_weight'] is not None else 'N/A'}, "
                f"packing_list={_fmt_weight(pl['effective_gross_weight']) if pl['effective_gross_weight'] is not None else 'N/A'}, "
                f"bol={_fmt_weight(bl['effective_gross_weight']) if bl['effective_gross_weight'] is not None else 'N/A'} kg "
                f"(spread {_fmt_weight(w_spread)} kg)."
            ),
            invoice_value=_fmt_weight(inv["effective_gross_weight"]) if inv["effective_gross_weight"] is not None else None,
            packing_list_value=_fmt_weight(pl["effective_gross_weight"]) if pl["effective_gross_weight"] is not None else None,
            bol_value=_fmt_weight(bl["effective_gross_weight"]) if bl["effective_gross_weight"] is not None else None,
            variance=_fmt_weight(w_spread),
        )

    total_vals = [
        v for v in (inv["effective_total"], pl["effective_total"], bl["effective_total"])
        if v is not None
    ]
    if len(total_vals) >= 2 and (max(total_vals) - min(total_vals)) != ZERO:
        v_spread = _q_money(max(total_vals) - min(total_vals))
        _add_issue(
            discrepancies,
            code="DOCUMENT_TOTAL_VALUE_MISMATCH",
            severity="CRITICAL",
            field="total_value",
            message=(
                "Declared total value mismatch across documents: "
                f"invoice={_fmt_money(inv['effective_total']) if inv['effective_total'] is not None else 'N/A'}, "
                f"packing_list={_fmt_money(pl['effective_total']) if pl['effective_total'] is not None else 'N/A'}, "
                f"bol={_fmt_money(bl['effective_total']) if bl['effective_total'] is not None else 'N/A'} "
                f"(spread {_fmt_money(v_spread)})."
            ),
            invoice_value=_fmt_money(inv["effective_total"]) if inv["effective_total"] is not None else None,
            packing_list_value=_fmt_money(pl["effective_total"]) if pl["effective_total"] is not None else None,
            bol_value=_fmt_money(bl["effective_total"]) if bl["effective_total"] is not None else None,
            variance=_fmt_money(v_spread),
        )

    # 6. Line-item reconciliation (SKU by SKU across invoice, packing_list, bol)
    bol_has_lines = len(bl["items"]) > 0
    all_skus = sorted(set(inv["by_sku"]) | set(pl["by_sku"]) | set(bl["by_sku"]))
    line_reconciliation: list[dict[str, Any]] = []

    for sku in all_skus:
        inv_line = inv["by_sku"].get(sku)
        pl_line = pl["by_sku"].get(sku)
        bl_line = bl["by_sku"].get(sku)
        line_status = "MATCHED"
        line_issues: list[str] = []

        # Missing SKU presence checks
        if inv_line is None:
            line_status = "DISCREPANCY"
            line_issues.append("SKU_MISSING_IN_INVOICE")
            _add_issue(
                discrepancies,
                code="SKU_MISSING_IN_INVOICE",
                severity="CRITICAL",
                field="sku",
                sku=sku,
                message=f"SKU '{sku}' appears on packing list/BOL but is missing from the commercial invoice.",
                packing_list_value=_fmt_qty(pl_line["qty"]) if pl_line else None,
                bol_value=_fmt_qty(bl_line["qty"]) if bl_line else None,
            )
        if pl_line is None:
            line_status = "DISCREPANCY"
            line_issues.append("SKU_MISSING_IN_PACKING_LIST")
            _add_issue(
                discrepancies,
                code="SKU_MISSING_IN_PACKING_LIST",
                severity="HIGH",
                field="sku",
                sku=sku,
                message=f"SKU '{sku}' is missing from the packing list.",
                invoice_value=_fmt_qty(inv_line["qty"]) if inv_line else None,
                bol_value=_fmt_qty(bl_line["qty"]) if bl_line else None,
            )
        if bol_has_lines and bl_line is None:
            line_status = "DISCREPANCY"
            line_issues.append("SKU_MISSING_IN_BOL")
            _add_issue(
                discrepancies,
                code="SKU_MISSING_IN_BOL",
                severity="HIGH",
                field="sku",
                sku=sku,
                message=f"SKU '{sku}' is missing from the bill of lading line items.",
                invoice_value=_fmt_qty(inv_line["qty"]) if inv_line else None,
                packing_list_value=_fmt_qty(pl_line["qty"]) if pl_line else None,
            )

        # Quantity reconciliation
        qtys = [ln["qty"] for ln in (inv_line, pl_line, bl_line) if ln is not None]
        if len(qtys) >= 2 and (max(qtys) - min(qtys)) != ZERO:
            q_spread = _q_qty(max(qtys) - min(qtys))
            line_status = "DISCREPANCY"
            line_issues.append("QTY_MISMATCH")
            _add_issue(
                discrepancies,
                code="QTY_MISMATCH",
                severity="CRITICAL",
                field="qty",
                sku=sku,
                message=(
                    f"Quantity mismatch for SKU '{sku}': "
                    f"invoice={_fmt_qty(inv_line['qty']) if inv_line else 'N/A'}, "
                    f"packing_list={_fmt_qty(pl_line['qty']) if pl_line else 'N/A'}, "
                    f"bol={_fmt_qty(bl_line['qty']) if bl_line else 'N/A'}."
                ),
                invoice_value=_fmt_qty(inv_line["qty"]) if inv_line else None,
                packing_list_value=_fmt_qty(pl_line["qty"]) if pl_line else None,
                bol_value=_fmt_qty(bl_line["qty"]) if bl_line else None,
                variance=_fmt_qty(q_spread),
            )

        # Line weight reconciliation
        weights = [
            ln["gross_weight_kg"] for ln in (inv_line, pl_line, bl_line)
            if ln is not None and ln["gross_weight_kg"] is not None
        ]
        if len(weights) >= 2 and (max(weights) - min(weights)) != ZERO:
            w_spread = _q_weight(max(weights) - min(weights))
            line_status = "DISCREPANCY"
            line_issues.append("LINE_WEIGHT_MISMATCH")
            _add_issue(
                discrepancies,
                code="LINE_WEIGHT_MISMATCH",
                severity="MEDIUM",
                field="weight_kg",
                sku=sku,
                message=f"Weight mismatch for SKU '{sku}' (spread {_fmt_weight(w_spread)} kg).",
                invoice_value=_fmt_weight(inv_line["gross_weight_kg"]) if inv_line and inv_line["gross_weight_kg"] is not None else None,
                packing_list_value=_fmt_weight(pl_line["gross_weight_kg"]) if pl_line and pl_line["gross_weight_kg"] is not None else None,
                bol_value=_fmt_weight(bl_line["gross_weight_kg"]) if bl_line and bl_line["gross_weight_kg"] is not None else None,
                variance=_fmt_weight(w_spread),
            )

        # Line unit price * qty vs extended line value check (invoice)
        if inv_line and inv_line["unit_price"] is not None and inv_line["line_value"] is not None:
            expected_val = _q_money(inv_line["qty"] * inv_line["unit_price"])
            actual_val = _q_money(inv_line["line_value"])
            if expected_val != actual_val:
                diff = _q_money(actual_val - expected_val)
                line_status = "DISCREPANCY"
                line_issues.append("LINE_EXTENSION_MISMATCH")
                _add_issue(
                    discrepancies,
                    code="LINE_EXTENSION_MISMATCH",
                    severity="CRITICAL",
                    field="line_value",
                    sku=sku,
                    message=(
                        f"Invoice line math error for SKU '{sku}': "
                        f"qty ({_fmt_qty(inv_line['qty'])}) * unit_price ({_fmt_money(inv_line['unit_price'])}) "
                        f"= {_fmt_money(expected_val)}, but line_total is {_fmt_money(actual_val)}."
                    ),
                    invoice_value=_fmt_money(actual_val),
                    variance=_fmt_money(diff),
                )

        # Cross-document line value reconciliation
        values = [
            _q_money(ln["line_value"]) for ln in (inv_line, pl_line, bl_line)
            if ln is not None and ln["line_value"] is not None
        ]
        if len(values) >= 2 and (max(values) - min(values)) != ZERO:
            v_spread = _q_money(max(values) - min(values))
            line_status = "DISCREPANCY"
            line_issues.append("LINE_VALUE_MISMATCH")
            _add_issue(
                discrepancies,
                code="LINE_VALUE_MISMATCH",
                severity="HIGH",
                field="line_value",
                sku=sku,
                message=f"Line value mismatch for SKU '{sku}' across documents (spread {_fmt_money(v_spread)}).",
                invoice_value=_fmt_money(inv_line["line_value"]) if inv_line and inv_line["line_value"] is not None else None,
                packing_list_value=_fmt_money(pl_line["line_value"]) if pl_line and pl_line["line_value"] is not None else None,
                bol_value=_fmt_money(bl_line["line_value"]) if bl_line and bl_line["line_value"] is not None else None,
                variance=_fmt_money(v_spread),
            )

        # HTS-10 format & cross-document HTS consistency
        if inv_line is not None:
            hts_issue = _inspect_hts(inv_line["hts_raw"], label=f"SKU {sku} (invoice)")
            if hts_issue:
                line_status = "DISCREPANCY"
                line_issues.append(hts_issue["code"])
                _add_issue(
                    discrepancies,
                    code=hts_issue["code"],
                    severity=hts_issue["severity"],
                    field="hts_code",
                    sku=sku,
                    message=hts_issue["message"],
                    invoice_value=hts_issue["raw_value"] or None,
                )

        hts_map = {
            name: ln["hts_normalized"]
            for name, ln in (("invoice", inv_line), ("packing_list", pl_line), ("bol", bl_line))
            if ln is not None and ln["hts_normalized"]
        }
        if len(set(hts_map.values())) > 1:
            line_status = "DISCREPANCY"
            line_issues.append("HTS_CODE_MISMATCH")
            _add_issue(
                discrepancies,
                code="HTS_CODE_MISMATCH",
                severity="HIGH",
                field="hts_code",
                sku=sku,
                message=f"HTSUS code mismatch for SKU '{sku}' across documents.",
                invoice_value=inv_line["hts_normalized"] if inv_line and inv_line["hts_normalized"] else None,
                packing_list_value=pl_line["hts_normalized"] if pl_line and pl_line["hts_normalized"] else None,
                bol_value=bl_line["hts_normalized"] if bl_line and bl_line["hts_normalized"] else None,
            )

        line_reconciliation.append(
            {
                "sku": sku,
                "status": line_status,
                "issue_codes": line_issues,
                "invoice_qty": _fmt_qty(inv_line["qty"]) if inv_line else None,
                "packing_list_qty": _fmt_qty(pl_line["qty"]) if pl_line else None,
                "bol_qty": _fmt_qty(bl_line["qty"]) if bl_line else None,
                "invoice_value": _fmt_money(inv_line["line_value"]) if inv_line and inv_line["line_value"] is not None else None,
                "hts_code": inv_line["hts_normalized"] if inv_line and inv_line["hts_normalized"] else None,
            }
        )

    # Sort discrepancies by severity for deterministic output
    discrepancies.sort(key=lambda d: (SEVERITY_ORDER.get(d["severity"], 99), d["code"], d["sku"] or ""))

    counts = {
        "CRITICAL": sum(1 for d in discrepancies if d["severity"] == "CRITICAL"),
        "HIGH": sum(1 for d in discrepancies if d["severity"] == "HIGH"),
        "MEDIUM": sum(1 for d in discrepancies if d["severity"] == "MEDIUM"),
        "LOW": sum(1 for d in discrepancies if d["severity"] == "LOW"),
    }
    if counts["CRITICAL"] > 0 or counts["HIGH"] > 0:
        status = "FAIL"
    elif counts["MEDIUM"] > 0 or counts["LOW"] > 0:
        status = "PASS_WITH_WARNINGS"
    else:
        status = "PASS"

    return {
        "status": status,
        "is_reconciled": status == "PASS",
        "currency": inv["currency"] or pl["currency"] or bl["currency"] or None,
        "discrepancy_count": len(discrepancies),
        "severity_counts": counts,
        "totals": {
            "invoice": {
                "total_qty": _fmt_qty(inv["line_qty_sum"]),
                "total_value": _fmt_money(inv["effective_total"]) if inv["effective_total"] is not None else None,
                "gross_weight_kg": _fmt_weight(inv["effective_gross_weight"]) if inv["effective_gross_weight"] is not None else None,
                "net_weight_kg": _fmt_weight(inv["effective_net_weight"]) if inv["effective_net_weight"] is not None else None,
                "package_count": inv["package_count"],
                "line_count": len(inv["items"]),
            },
            "packing_list": {
                "total_qty": _fmt_qty(pl["line_qty_sum"]),
                "total_value": _fmt_money(pl["effective_total"]) if pl["effective_total"] is not None else None,
                "gross_weight_kg": _fmt_weight(pl["effective_gross_weight"]) if pl["effective_gross_weight"] is not None else None,
                "net_weight_kg": _fmt_weight(pl["effective_net_weight"]) if pl["effective_net_weight"] is not None else None,
                "package_count": pl["package_count"],
                "line_count": len(pl["items"]),
            },
            "bol": {
                "total_qty": _fmt_qty(bl["line_qty_sum"]),
                "total_value": _fmt_money(bl["effective_total"]) if bl["effective_total"] is not None else None,
                "gross_weight_kg": _fmt_weight(bl["effective_gross_weight"]) if bl["effective_gross_weight"] is not None else None,
                "net_weight_kg": _fmt_weight(bl["effective_net_weight"]) if bl["effective_net_weight"] is not None else None,
                "package_count": bl["package_count"],
                "line_count": len(bl["items"]),
            },
        },
        "line_reconciliation": line_reconciliation,
        "discrepancies": discrepancies,
    }


def _compute_iso6346_check_digit(first_ten: str) -> int:
    """Compute ISO 6346 check digit for the first 10 characters (4 letters + 6 digits)."""
    total = 0
    for idx, ch in enumerate(first_ten):
        if idx < 4:
            value = ISO6346_CHAR_MAP[ch]
        else:
            value = int(ch)
        total += value * (2 ** idx)
    return (total % 11) % 10


def _validate_container(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"[\s\-]", "", str(raw).strip().upper())
    match = _CONTAINER_RE.match(cleaned)
    if not match:
        return {
            "container": str(raw).strip(),
            "normalized": cleaned,
            "valid": False,
            "error": (
                "Invalid ISO 6346 container format; expected 4 uppercase letters "
                "(3 owner + 1 equipment category), 6 digits, and 1 check digit (11 chars total)."
            ),
        }

    owner, category, serial, check_char = match.groups()
    expected = _compute_iso6346_check_digit(owner + category + serial)
    actual = int(check_char)
    check_digit_ok = expected == actual
    warnings: list[str] = []
    if category not in ISO6346_CATEGORIES:
        warnings.append(
            f"Equipment category '{category}' is non-standard (standard ISO 6346 codes: U, J, Z)."
        )

    return {
        "container": str(raw).strip(),
        "normalized": cleaned,
        "valid": check_digit_ok,
        "owner_code": owner,
        "category_code": category,
        "category_label": ISO6346_CATEGORIES.get(category, "Non-standard / unknown"),
        "serial_number": serial,
        "actual_check_digit": actual,
        "expected_check_digit": expected,
        "check_digit_match": check_digit_ok,
        "warnings": warnings,
        "error": None if check_digit_ok else f"Check digit mismatch: got {actual}, expected {expected}.",
    }


def _validate_locode(raw: str) -> dict[str, Any]:
    cleaned = re.sub(r"[\s\-]", "", str(raw).strip().upper())
    match = _LOCODE_RE.match(cleaned)
    if not match:
        return {
            "locode": str(raw).strip(),
            "normalized": cleaned,
            "valid_format": False,
            "in_bundled_directory": False,
            "verification_status": "INVALID_FORMAT",
            "country_code": None,
            "location_code": None,
            "name": None,
            "country_name": None,
            "modes": [],
            "error": (
                "Invalid UN/LOCODE format; expected 2-letter ISO 3166-1 alpha-2 country code "
                "followed by 3 characters (A-Z, 2-9)."
            ),
        }

    country_code, location_code = match.groups()
    bundled = BUNDLED_UNLOCODES.get(cleaned)
    if bundled:
        name, country_name, modes = bundled
        return {
            "locode": str(raw).strip(),
            "normalized": cleaned,
            "valid_format": True,
            "in_bundled_directory": True,
            "verification_status": "VERIFIED",
            "country_code": country_code,
            "location_code": location_code,
            "name": name,
            "country_name": country_name,
            "modes": list(modes),
            "error": None,
        }

    return {
        "locode": str(raw).strip(),
        "normalized": cleaned,
        "valid_format": True,
        "in_bundled_directory": False,
        "verification_status": "FORMAT_VALID_UNLISTED",
        "country_code": country_code,
        "location_code": location_code,
        "name": None,
        "country_name": COUNTRY_NAMES.get(country_code),
        "modes": [],
        "error": None,
    }


def validate_trade_identifiers(
    containers: Optional[list[str]] = None,
    locodes: Optional[list[str]] = None,
    incoterm: Optional[str] = None,
    origin_country: Optional[str] = None,
) -> dict[str, Any]:
    """Validate ISO 6346 container check digits, UN/LOCODEs, origin country, and Incoterms 2020."""
    container_list = containers or []
    locode_list = locodes or []
    container_results = [_validate_container(c) for c in container_list]
    locode_results = [_validate_locode(loc) for loc in locode_list]

    warnings: list[str] = []
    errors: list[str] = []

    for c_res in container_results:
        if not c_res["valid"]:
            errors.append(f"Container '{c_res['container']}': {c_res['error']}")
        warnings.extend(c_res.get("warnings", []))

    for l_res in locode_results:
        if not l_res["valid_format"]:
            errors.append(f"UN/LOCODE '{l_res['locode']}': {l_res['error']}")
        elif not l_res["in_bundled_directory"]:
            warnings.append(
                f"UN/LOCODE '{l_res['normalized']}' has valid syntax but is not in the bundled major-hub directory."
            )

    # Incoterms 2020 matrix lookup
    incoterm_norm = str(incoterm).strip().upper() if incoterm else ""
    incoterm_result: dict[str, Any]
    if not incoterm_norm:
        incoterm_result = {
            "code": None,
            "valid": False,
            "matrix_available": False,
            "supported_terms": list(INCOTERMS_2020_MATRIX.keys()),
            "error": "No Incoterm provided.",
        }
    elif incoterm_norm in INCOTERMS_2020_MATRIX:
        spec = INCOTERMS_2020_MATRIX[incoterm_norm]
        incoterm_result = {
            "code": incoterm_norm,
            "valid": True,
            "matrix_available": True,
            "name": spec["name"],
            "transport_modes": spec["transport_modes"],
            "risk_transfer_point": spec["risk_transfer_point"],
            "responsibilities": dict(spec["responsibilities"]),
            "us_cbp_valuation_note": spec["us_cbp_valuation_note"],
            "adjustments_to_review": list(spec["adjustments_to_review"]),
            "error": None,
        }
    elif incoterm_norm in OTHER_ICC_2020_TERMS:
        warnings.append(
            f"Incoterm '{incoterm_norm}' is a valid ICC Incoterms 2020 rule, "
            "but this matrix only details EXW, FOB, CIF, DAP, and DDP."
        )
        incoterm_result = {
            "code": incoterm_norm,
            "valid": True,
            "matrix_available": False,
            "supported_terms": list(INCOTERMS_2020_MATRIX.keys()),
            "error": None,
        }
    else:
        errors.append(
            f"Incoterm '{incoterm_norm}' is not recognized. Supported primary terms: "
            + ", ".join(INCOTERMS_2020_MATRIX.keys())
            + "."
        )
        incoterm_result = {
            "code": incoterm_norm,
            "valid": False,
            "matrix_available": False,
            "supported_terms": list(INCOTERMS_2020_MATRIX.keys()),
            "error": f"Unknown Incoterm '{incoterm_norm}'.",
        }

    # Origin country validation
    origin_norm = str(origin_country).strip().upper() if origin_country else ""
    origin_notes: list[str] = []
    if not origin_norm:
        origin_result = {
            "code": None,
            "valid_format": False,
            "known_country": False,
            "name": None,
            "compliance_notes": [],
            "error": "No origin_country provided.",
        }
    elif not _ISO2_RE.match(origin_norm):
        errors.append(f"Origin country '{origin_country}' must be an ISO 3166-1 alpha-2 code (e.g. 'CN', 'DE', 'MX').")
        origin_result = {
            "code": origin_norm,
            "valid_format": False,
            "known_country": False,
            "name": None,
            "compliance_notes": [],
            "error": "Invalid ISO 3166-1 alpha-2 country code format.",
        }
    else:
        if origin_norm in {"CN", "HK"}:
            origin_notes.append(
                "Post-de minimis advisory: US Section 321 Entry Type 86 duty-free clearance is suspended; "
                "verify HTSUS chapter 99/additional tariff provisions and full 10-digit classification."
            )
        elif origin_norm in {"CA", "MX"}:
            origin_notes.append(
                "USMCA partner origin: verify whether a valid USMCA Certification of Origin applies "
                "and keep origin criteria documentation on file."
            )
        origin_result = {
            "code": origin_norm,
            "valid_format": True,
            "known_country": origin_norm in COUNTRY_NAMES,
            "name": COUNTRY_NAMES.get(origin_norm),
            "compliance_notes": origin_notes,
            "error": None,
        }
        if origin_norm not in COUNTRY_NAMES:
            warnings.append(
                f"Origin country '{origin_norm}' has valid alpha-2 syntax but is not in the bundled country name table."
            )

    all_valid = (
        all(c["valid"] for c in container_results)
        and all(l["valid_format"] for l in locode_results)
        and (not incoterm_norm or incoterm_result["valid"])
        and (not origin_norm or origin_result["valid_format"])
    )

    return {
        "valid": all_valid,
        "status": "PASS" if all_valid and not warnings else ("PASS_WITH_WARNINGS" if all_valid else "FAIL"),
        "containers": container_results,
        "locodes": locode_results,
        "incoterm": incoterm_result,
        "origin_country": origin_result,
        "errors": errors,
        "warnings": warnings,
    }


def _normalize_pga_flags(raw_flags: Any) -> list[str]:
    if raw_flags is None:
        return []
    out: list[str] = []
    if isinstance(raw_flags, dict):
        for key, val in raw_flags.items():
            if val is True or (isinstance(val, str) and val.strip().lower() in {"1", "true", "yes", "required"}):
                out.append(str(key).strip().upper())
    elif isinstance(raw_flags, (list, tuple, set)):
        for item in raw_flags:
            text = str(item).strip().upper()
            if text:
                out.append(text)
    elif isinstance(raw_flags, str) and raw_flags.strip():
        for part in raw_flags.split(","):
            text = part.strip().upper()
            if text:
                out.append(text)
    return sorted(set(out))


def classify_us_entry_type(
    value_usd: Any,
    items: Optional[list[dict[str, Any]]] = None,
    pga_flags: Any = None,
) -> dict[str, Any]:
    """Classify US CBP entry type under post-de minimis rules.

    - Explicitly flags Entry Type 86 (Section 321 *de minimis*) as **SUSPENDED**.
    - Routes **Entry Type 11 (Informal)** when ``value_usd <= $2,500.00`` and no
      PGA/formal-entry restrictions apply.
    - Routes **Entry Type 01 (Formal)** when ``value_usd > $2,500.00`` or any
      PGA-regulated / formal-entry trigger is present.
    - Validates every item for a full 10-digit HTSUS code and emits clear warnings.
    """
    dec_val = _d(value_usd)
    if dec_val is None or dec_val < ZERO:
        raise ValueError("value_usd must be a non-negative decimal number.")
    value = _q_money(dec_val)

    item_list = items if isinstance(items, list) else []
    triggered_pga = set(_normalize_pga_flags(pga_flags))

    item_hts_issues: list[dict[str, str]] = []
    valid_hts_count = 0
    missing_hts_count = 0
    invalid_hts_count = 0

    for idx, item in enumerate(item_list, start=1):
        if not isinstance(item, dict):
            continue
        raw_sku = _first_present(item, ("sku", "part_number", "item_id", "description"))
        label = str(raw_sku).strip() if raw_sku else f"item #{idx}"
        raw_hts = _first_present(item, ("hts_code", "hts", "htsus", "tariff_code", "hs_code"))
        issue = _inspect_hts(raw_hts, label=label)
        if issue is None:
            valid_hts_count += 1
        else:
            item_hts_issues.append(issue)
            if issue["code"] == "HTS_MISSING":
                missing_hts_count += 1
            else:
                invalid_hts_count += 1

        # Collect item-level PGA flags if supplied
        if item.get("pga_regulated") is True:
            triggered_pga.add("PGA_REGULATED")
        for flag in _normalize_pga_flags(item.get("pga_flags")):
            triggered_pga.add(flag)

    pga_sorted = sorted(triggered_pga)
    warnings: list[str] = []
    flags: list[str] = ["TYPE_86_SUSPENDED"]
    reasons: list[str] = []

    was_historically_de_minimis = value <= DE_MINIMIS_THRESHOLD_USD
    if was_historically_de_minimis:
        flags.append("HISTORICAL_DE_MINIMIS_BAND")
        warnings.append(
            f"Shipment value (${_fmt_money(value)}) is <= $800.00, which historically qualified for "
            "Section 321 Entry Type 86 (de minimis). Entry Type 86 is SUSPENDED and cannot be filed."
        )
    else:
        warnings.append(
            "Entry Type 86 (Section 321 de minimis) is SUSPENDED and unavailable."
        )

    requires_formal = False
    if value > INFORMAL_ENTRY_THRESHOLD_USD:
        requires_formal = True
        flags.append("EXCEEDS_INFORMAL_THRESHOLD")
        reasons.append(
            f"Declared value (${_fmt_money(value)}) exceeds the $2,500.00 informal entry threshold."
        )
    else:
        reasons.append(
            f"Declared value (${_fmt_money(value)}) is at or below the $2,500.00 informal entry threshold."
        )

    if pga_sorted:
        requires_formal = True
        flags.append("PGA_REGULATED")
        reasons.append(
            "PGA / special compliance flag(s) detected: " + ", ".join(pga_sorted) + "."
        )
        if "AD_CVD" in pga_sorted:
            flags.append("AD_CVD_ENTRY_TYPE_03_REVIEW")
            warnings.append(
                "AD_CVD flag detected: verify whether Entry Type 03 (AD/CVD formal consumption) "
                "is required instead of standard Entry Type 01."
            )

    if item_hts_issues:
        flags.append("HTS_10_INCOMPLETE")
        for issue in item_hts_issues:
            warnings.append(issue["message"])
    elif not item_list:
        flags.append("NO_LINE_ITEMS_PROVIDED")
        warnings.append(
            "No line items provided; supply items with 10-digit HTSUS codes to verify tariff readiness."
        )

    if requires_formal:
        recommended_type = "01"
        entry_label = "Formal Consumption Entry (Type 01)"
        next_actions = [
            "File as Formal Entry Type 01 (or Type 03 if AD/CVD order applies).",
            "Confirm valid Customs Bond (single-transaction or continuous) is on file.",
            "Prepare commercial invoice, packing list, BOL/AWB, and complete 10-digit HTSUS codes.",
        ]
        if pga_sorted:
            next_actions.append(
                f"Submit required Partner Government Agency (PGA) message sets: {', '.join(pga_sorted)}."
            )
    else:
        recommended_type = "11"
        entry_label = "Informal Entry (Type 11)"
        next_actions = [
            "Route as Informal Entry Type 11 (replacing suspended Entry Type 86).",
            "Confirm no hidden PGA, quota, textile restriction, or AD/CVD obligations apply.",
            "Ensure every line item carries a validated 10-digit HTSUS code and accurate country of origin.",
        ]

    return {
        "value_usd": _fmt_money(value),
        "recommended_entry_type": recommended_type,
        "entry_type_label": entry_label,
        "requires_formal_entry": requires_formal,
        "type_86_status": "SUSPENDED",
        "type_86_eligible": False,
        "was_historically_de_minimis": was_historically_de_minimis,
        "thresholds_usd": {
            "historical_de_minimis": _fmt_money(DE_MINIMIS_THRESHOLD_USD),
            "informal_entry_max": _fmt_money(INFORMAL_ENTRY_THRESHOLD_USD),
        },
        "reasons": reasons,
        "flags": flags,
        "pga_agencies_triggered": [
            {"code": code, "description": KNOWN_PGA_AGENCIES.get(code, "Partner Government Agency / special flag")}
            for code in pga_sorted
        ],
        "hts_validation_summary": {
            "total_items": len(item_list),
            "valid_10_digit": valid_hts_count,
            "missing": missing_hts_count,
            "invalid_or_truncated": invalid_hts_count,
            "item_issues": item_hts_issues,
        },
        "warnings": warnings,
        "next_actions": next_actions,
    }
