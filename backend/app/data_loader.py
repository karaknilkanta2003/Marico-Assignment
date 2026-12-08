"""Phase 1 - Load the Marico synthetic Excel workbook into SQLite.

Steps
1. Read every sheet with Pandas.
2. Standardise: header matching, snake_case column names, trimmed strings,
   upper-case IDs, numeric/date coercion, empty-row and duplicate removal.
3. Validate and repair: referential integrity, negative/missing values,
   stock-status consistency, language mismatches, README record counts, ...
   Every finding is logged as a data-quality issue with a resolution.
4. Derive helper columns (pack size in ml/g, calling window start/end,
   rural flag, display names, data "as of" date).
5. Write master tables to SQLite, store the data-quality log and metadata.
6. Generate docs/data_assumptions.md.

Run:  python -m app.data_loader [--excel PATH] [--db PATH] [--reset] [--no-report]
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import pandas as pd

from . import config
from .db import get_connection, init_schema

# ---------------------------------------------------------------------------
# Sheet definitions: Excel column -> database column
# ---------------------------------------------------------------------------
SHEETS: dict[str, dict[str, str]] = {
    "Retailer_Master": {
        "Retailer_ID": "retailer_id",
        "Retailer_Name": "retailer_name",
        "City": "city",
        "State": "state",
        "Preferred_Language": "preferred_language",
        "Outlet_Type": "outlet_type",
        "Retailer_Segment": "retailer_segment",
        "Distributor_ID": "distributor_id",
        "Synthetic_Contact_ID": "synthetic_contact_id",
        "Estimated_Monthly_Sales_INR": "estimated_monthly_sales_inr",
    },
    "Product_Master": {
        "SKU_ID": "sku_id",
        "Brand": "brand",
        "Product_Name": "product_name",
        "Pack_Size": "pack_size",
        "Category": "category",
        "MRP_INR": "mrp_inr",
        "Distributor_Billing_Price_INR": "billing_price_inr",
        "Selling_Unit": "selling_unit",
        "MOQ_Units": "moq_units",
    },
    "Purchase_History": {
        "Transaction_ID": "transaction_id",
        "Retailer_ID": "retailer_id",
        "SKU_ID": "sku_id",
        "Order_Date": "order_date",
        "Last_Order_Quantity_Units": "last_order_qty",
        "Previous_Order_Quantity_Units": "previous_order_qty",
        "Average_Monthly_Quantity_Units": "avg_monthly_qty",
        "Days_Since_Last_Order": "days_since_last_order",
    },
    "Distributor_Inventory": {
        "Distributor_ID": "distributor_id",
        "SKU_ID": "sku_id",
        "Available_Stock_Units": "available_stock_units",
        "Stock_Status": "stock_status",
        "Last_Updated": "last_updated",
    },
    "Retailer_Preferences": {
        "Retailer_ID": "retailer_id",
        "Preferred_Calling_Window": "preferred_calling_window",
        "Preferred_Language": "preferred_language",
        "Preferred_Brands": "preferred_brands",
        "Purchase_Frequency_Days": "purchase_frequency_days",
        "Typical_Order_Value_INR": "typical_order_value_inr",
        "Cross_Sell_Opportunity": "cross_sell_opportunity",
        "Do_Not_Call_Flag": "do_not_call",
    },
    "Call_Scenarios": {
        "Scenario_ID": "scenario_id",
        "Scenario_Name": "scenario_name",
        "Retailer_Statement_or_Setup": "setup",
        "Expected_Agent_Behaviour": "expected_behaviour",
        "Pass_Criteria": "pass_criteria",
    },
}

STOCK_OUT, STOCK_LOW, STOCK_OK = "Out of stock", "Low stock", "Available"

# Assumptions written into docs/data_assumptions.md (business rules applied by the system).
ASSUMPTIONS = [
    "**Reference date.** All `Days_Since_Last_Order` values are measured from the data snapshot date "
    "(Order_Date + Days_Since_Last_Order), not from today's date. The scoring engine uses this as-of date.",
    "**Stock source.** Stock is always checked at the retailer's mapped distributor "
    "(`Retailer_Master.Distributor_ID`). A distributor-SKU pair missing from inventory is treated as 0 units.",
    "**Stock cap.** The agent never recommends or accepts a quantity above `Available_Stock_Units`.",
    "**Stock status.** Derived from units: 0 = Out of stock, 1-15 = Low stock, 16+ = Available "
    "(thresholds inferred from the workbook). If the sheet's label disagrees with its units, units win.",
    "**Pricing.** Order value = quantity x `Distributor_Billing_Price_INR`. MRP is shown for reference only. "
    "No discounts are applied by the agent.",
    "**Units.** All quantities are sellable units (pieces / packs / sachets). `MOQ_Units` is the minimum per line.",
    "**Litres.** Saffola Gold exists as 1-litre (P006) and 5-litre (P007) packs. \"10 litre Saffola Gold\" is "
    "ambiguous (10 x 1 L or 2 x 5 L), so the agent confirms the pack before adding it.",
    "**Boxes / cases.** No box-to-piece conversion exists in the data, so the agent asks the retailer for pieces "
    "and never guesses a conversion.",
    "**Identity.** Retailer names are not unique, so retailers are identified by `Retailer_ID` / "
    "`Synthetic_Contact_ID`, never by name alone.",
    "**Language.** If Retailer_Master and Retailer_Preferences disagree, Retailer_Preferences wins.",
    "**Do-Not-Call.** Retailers with `Do_Not_Call_Flag = Yes` (or a DNC request captured during a call) are never "
    "placed on the call list.",
    "**Segment.** `Retailer_Segment` mixes size (Low/Medium/High) with geography (Rural / Semi-urban). "
    "An `is_rural` flag is derived; rural outlets are treated as 'Low' size for scoring.",
    "**Purchase history** is a per retailer-SKU summary (one row per pair), not a transaction log. "
    "If duplicates appear, the most recent order is kept.",
]


# ---------------------------------------------------------------------------
# Data-quality log
# ---------------------------------------------------------------------------
@dataclass
class DQIssue:
    check_name: str
    severity: str  # ERROR (data fixed/dropped) | WARNING (suspicious) | INFO (observation)
    sheet: str
    detail: str
    affected_count: int = 0
    resolution: str = ""


@dataclass
class DQReport:
    issues: list[DQIssue] = field(default_factory=list)

    def add(self, check: str, severity: str, sheet: str, detail: str, count: int = 0, resolution: str = "") -> None:
        self.issues.append(DQIssue(check, severity, sheet, detail, int(count), resolution))

    def by_severity(self, severity: str) -> list[DQIssue]:
        return [i for i in self.issues if i.severity == severity]


@dataclass
class LoadResult:
    db_path: Path
    as_of_date: str | None
    counts: dict[str, int]
    report: DQReport


class DataLoadError(RuntimeError):
    """Raised when the workbook cannot be loaded at all (missing file/sheet/column)."""


# ---------------------------------------------------------------------------
# Small parsing helpers
# ---------------------------------------------------------------------------
_PACK_RE = re.compile(r"([\d.]+)\s*(ml|millilitre|l|ltr|litre|liter|litres|liters|g|gm|gms|gram|grams|kg|kgs)\b", re.I)
_WINDOW_RE = re.compile(r"^\s*(\d{1,2})[:.](\d{2})\s*[-–to]+\s*(\d{1,2})[:.](\d{2})\s*$", re.I)


def parse_pack_size(text: str) -> tuple[float | None, str | None]:
    """'500 ml' -> (500, 'ml'); '1 litre' -> (1000, 'ml'); '1 kg' -> (1000, 'g')."""
    if not isinstance(text, str):
        return None, None
    m = _PACK_RE.search(text)
    if not m:
        return None, None
    value, unit = float(m.group(1)), m.group(2).lower()
    if unit in {"l", "ltr", "litre", "liter", "litres", "liters"}:
        return value * 1000, "ml"
    if unit in {"ml", "millilitre"}:
        return value, "ml"
    if unit in {"kg", "kgs"}:
        return value * 1000, "g"
    return value, "g"


def parse_calling_window(text: str) -> tuple[str | None, str | None]:
    """'15:00-17:00' -> ('15:00', '17:00')."""
    if not isinstance(text, str):
        return None, None
    m = _WINDOW_RE.match(text)
    if not m:
        return None, None
    h1, m1, h2, m2 = (int(x) for x in m.groups())
    if not (0 <= h1 < 24 and 0 <= h2 < 24 and m1 < 60 and m2 < 60):
        return None, None
    return f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}"


def derive_stock_status(units: int) -> str:
    if units <= 0:
        return STOCK_OUT
    if units <= config.LOW_STOCK_MAX_UNITS:
        return STOCK_LOW
    return STOCK_OK


def _yes_no_to_int(value) -> int | None:
    if pd.isna(value):
        return None
    s = str(value).strip().lower()
    if s in {"yes", "y", "true", "1"}:
        return 1
    if s in {"no", "n", "false", "0"}:
        return 0
    return None


def _norm_header(h: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(h).lower())


# ---------------------------------------------------------------------------
# Reading & standardising
# ---------------------------------------------------------------------------
def read_workbook(excel_path: Path) -> dict[str, pd.DataFrame]:
    if not excel_path.exists():
        raise DataLoadError(f"Workbook not found: {excel_path}")
    try:
        sheets = pd.read_excel(excel_path, sheet_name=None)
    except Exception as exc:  # pragma: no cover - depends on file corruption
        raise DataLoadError(f"Could not read workbook {excel_path}: {exc}") from exc
    missing = [s for s in SHEETS if s not in sheets]
    if missing:
        raise DataLoadError(f"Workbook is missing required sheet(s): {', '.join(missing)}")
    return sheets


def standardise(df: pd.DataFrame, sheet: str, report: DQReport) -> pd.DataFrame:
    """Match headers tolerant of case/spacing, rename to db columns, trim strings, drop junk rows."""
    mapping = SHEETS[sheet]
    lookup = {_norm_header(c): c for c in df.columns}
    rename, missing = {}, []
    for excel_col, db_col in mapping.items():
        actual = lookup.get(_norm_header(excel_col))
        if actual is None:
            missing.append(excel_col)
        else:
            rename[actual] = db_col
    if missing:
        raise DataLoadError(f"Sheet '{sheet}' is missing column(s): {', '.join(missing)}")

    out = df[list(rename)].rename(columns=rename).copy()
    for col in out.columns:
        if out[col].dtype == object or pd.api.types.is_string_dtype(out[col]):
            out[col] = out[col].map(lambda v: v.strip() if isinstance(v, str) else v)
            out[col] = out[col].replace("", pd.NA)
    for col in out.columns:
        if col.endswith("_id") and col != "synthetic_contact_id":
            out[col] = out[col].map(lambda v: re.sub(r"\s+", "", v).upper() if isinstance(v, str) else v)

    before = len(out)
    out = out.dropna(how="all")
    if len(out) < before:
        report.add("empty_rows", "INFO", sheet, "Fully empty rows removed.", before - len(out), "Dropped.")

    dups = int(out.duplicated().sum())
    if dups:
        out = out.drop_duplicates()
        report.add("duplicate_rows", "ERROR", sheet, "Exact duplicate rows found.", dups, "Duplicates dropped.")
    return out.reset_index(drop=True)


def coerce_numeric(df: pd.DataFrame, cols: list[str], sheet: str, report: DQReport,
                   *, integer: bool = True, min_value: float | None = 0) -> pd.DataFrame:
    for col in cols:
        raw = df[col]
        num = pd.to_numeric(raw, errors="coerce")
        bad = int((num.isna() & raw.notna()).sum())
        if bad:
            report.add("non_numeric", "ERROR", sheet, f"Column '{col}' has non-numeric values.", bad,
                       "Set to missing.")
        if min_value is not None:
            neg = int((num < min_value).sum())
            if neg:
                report.add("below_minimum", "ERROR", sheet, f"Column '{col}' has values below {min_value}.", neg,
                           f"Clipped to {min_value}.")
                num = num.clip(lower=min_value)
        df[col] = num.round().astype("Int64") if integer else num.astype(float)
    return df


def drop_missing(df: pd.DataFrame, cols: list[str], sheet: str, report: DQReport) -> pd.DataFrame:
    mask = df[cols].isna().any(axis=1)
    n = int(mask.sum())
    if n:
        report.add("missing_required", "ERROR", sheet, f"Rows missing required field(s) {cols}.", n,
                   "Rows dropped.")
    return df[~mask].reset_index(drop=True)


def drop_duplicate_keys(df: pd.DataFrame, keys: list[str], sheet: str, report: DQReport,
                        sort_by: str | None = None) -> pd.DataFrame:
    dup = int(df.duplicated(keys).sum())
    if dup:
        if sort_by:
            df = df.sort_values(sort_by, ascending=False, na_position="last")
        df = df.drop_duplicates(keys, keep="first")
        report.add("duplicate_key", "ERROR", sheet, f"Duplicate key {keys}.", dup,
                   "Kept the most recent row." if sort_by else "Kept first occurrence.")
    return df.reset_index(drop=True)


# ---------------------------------------------------------------------------
# Sheet-specific cleaning
# ---------------------------------------------------------------------------
def clean_products(df: pd.DataFrame, report: DQReport) -> pd.DataFrame:
    sheet = "Product_Master"
    df = coerce_numeric(df, ["mrp_inr", "billing_price_inr"], sheet, report, integer=False)
    df = coerce_numeric(df, ["moq_units"], sheet, report)
    df = drop_missing(df, ["sku_id", "brand", "product_name", "pack_size", "billing_price_inr"], sheet, report)
    df = drop_duplicate_keys(df, ["sku_id"], sheet, report)

    zero_price = int((df["billing_price_inr"] <= 0).sum())
    if zero_price:
        report.add("zero_price", "WARNING", sheet, "SKUs with billing price <= 0.", zero_price,
                   "Kept; agent cannot price these lines.")

    above_mrp = df[df["mrp_inr"].notna() & (df["billing_price_inr"] > df["mrp_inr"])]
    if len(above_mrp):
        report.add("price_above_mrp", "WARNING", sheet,
                   f"Billing price above MRP for {', '.join(above_mrp.sku_id)}.", len(above_mrp), "Kept as is.")

    moq_missing = int(df["moq_units"].isna().sum())
    if moq_missing:
        report.add("moq_default", "WARNING", sheet, "Missing MOQ_Units.", moq_missing, "Defaulted to 1.")
    df["moq_units"] = df["moq_units"].fillna(1).clip(lower=1)

    parsed = df["pack_size"].map(parse_pack_size)
    df["pack_size_value"] = parsed.map(lambda t: t[0])
    df["pack_size_unit"] = parsed.map(lambda t: t[1])
    unparsed = df[df["pack_size_value"].isna()]
    if len(unparsed):
        report.add("pack_size_unparsed", "WARNING", sheet,
                   f"Pack size not parseable for {', '.join(unparsed.sku_id)}.", len(unparsed),
                   "Kept text only; size matching disabled for these SKUs.")
    df["display_name"] = df["product_name"] + " " + df["pack_size"]

    # Same product line sold in several pack sizes -> the agent must confirm the pack.
    multi = df.groupby("product_name")["pack_size"].apply(list)
    multi = multi[multi.map(len) > 1]
    if len(multi):
        detail = "; ".join(f"{name} ({', '.join(sizes)})" for name, sizes in multi.items())
        report.add("multi_pack_products", "INFO", sheet,
                   f"Product lines with several pack sizes: {detail}.", len(multi),
                   "Agent must confirm pack size when the retailer names only the product.")

    if not df["selling_unit"].fillna("").str.contains("box|case|carton", case=False).any():
        report.add("no_box_conversion", "INFO", sheet,
                   "No box/case/carton unit or pieces-per-box conversion is provided.", 0,
                   "Agent asks the retailer to state quantities in pieces.")
    return df


def clean_retailers(df: pd.DataFrame, report: DQReport) -> pd.DataFrame:
    sheet = "Retailer_Master"
    df = coerce_numeric(df, ["estimated_monthly_sales_inr"], sheet, report, integer=False)
    df = drop_missing(df, ["retailer_id", "retailer_name", "distributor_id"], sheet, report)
    df = drop_duplicate_keys(df, ["retailer_id"], sheet, report)

    dup_contact = df["synthetic_contact_id"].notna() & df.duplicated("synthetic_contact_id", keep=False)
    if dup_contact.any():
        report.add("duplicate_contact", "ERROR", sheet, "Synthetic_Contact_ID shared by several retailers.",
                   int(dup_contact.sum()), "Contact ID cleared for the duplicates (identify by Retailer_ID).")
        df.loc[dup_contact, "synthetic_contact_id"] = pd.NA

    dup_names = df[df.duplicated("retailer_name", keep=False)]
    if len(dup_names):
        same_city = dup_names[dup_names.duplicated(["retailer_name", "city"], keep=False)]
        report.add("duplicate_names", "INFO", sheet,
                   f"{dup_names.retailer_name.nunique()} retailer names are shared by {len(dup_names)} retailers"
                   f" ({len(same_city)} of them even share the same city).",
                   len(dup_names), "Identify retailers by Retailer_ID / contact ID, never by name.")

    seg = df["retailer_segment"].fillna("")
    df["is_rural"] = seg.str.contains("rural", case=False).astype(int)
    if df["is_rural"].any():
        report.add("mixed_segment", "INFO", sheet,
                   "Retailer_Segment mixes size (Low/Medium/High) and geography (Rural / Semi-urban).",
                   int(df["is_rural"].sum()), "Derived is_rural flag; rural treated as 'Low' size in scoring.")
    return df


def clean_preferences(df: pd.DataFrame, retailers: pd.DataFrame, brands: list[str], report: DQReport) -> pd.DataFrame:
    sheet = "Retailer_Preferences"
    df = coerce_numeric(df, ["purchase_frequency_days"], sheet, report, min_value=1)
    df = coerce_numeric(df, ["typical_order_value_inr"], sheet, report, integer=False)
    df = drop_missing(df, ["retailer_id"], sheet, report)
    df = drop_duplicate_keys(df, ["retailer_id"], sheet, report)

    unknown = ~df["retailer_id"].isin(retailers["retailer_id"])
    if unknown.any():
        report.add("orphan_preferences", "ERROR", sheet, "Preferences for retailers not in Retailer_Master.",
                   int(unknown.sum()), "Rows dropped.")
        df = df[~unknown]

    missing = retailers.loc[~retailers["retailer_id"].isin(df["retailer_id"]), ["retailer_id", "preferred_language"]]
    if len(missing):
        report.add("missing_preferences", "WARNING", sheet, "Retailers with no preference row.", len(missing),
                   "Default preferences created (no DNC, language from Retailer_Master).")
        df = pd.concat([df, missing.assign(do_not_call="No")], ignore_index=True)

    # Do-not-call flag
    dnc = df["do_not_call"].map(_yes_no_to_int)
    bad = int(dnc.isna().sum())
    if bad:
        report.add("dnc_unreadable", "WARNING", sheet, "Do_Not_Call_Flag values not Yes/No.", bad,
                   "Treated as Yes (do not call) to stay safe.")
    df["do_not_call"] = dnc.fillna(1).astype(int)

    # Calling window
    windows = df["preferred_calling_window"].map(parse_calling_window)
    df["calling_window_start"] = windows.map(lambda t: t[0])
    df["calling_window_end"] = windows.map(lambda t: t[1])
    bad_win = int(df["calling_window_start"].isna().sum())
    if bad_win:
        report.add("calling_window_unparsed", "WARNING", sheet, "Calling window missing or unreadable.", bad_win,
                   "No window restriction applied (business hours used).")

    # Preferred brands -> canonical brand names
    canon = {re.sub(r"[^a-z]", "", b.lower()): b for b in brands}
    unknown_brands: set[str] = set()

    def _brands(value) -> str | None:
        if not isinstance(value, str):
            return None
        result = []
        for part in re.split(r"[,/;|]", value):
            key = re.sub(r"[^a-z]", "", part.lower())
            if not key:
                continue
            if key in canon:
                result.append(canon[key])
            else:
                unknown_brands.add(part.strip())
        return ", ".join(dict.fromkeys(result)) or None

    df["preferred_brands"] = df["preferred_brands"].map(_brands)
    if unknown_brands:
        report.add("unknown_brands", "WARNING", sheet,
                   f"Preferred brands not in Product_Master: {', '.join(sorted(unknown_brands))}.",
                   len(unknown_brands), "Ignored.")

    # Language consistency with Retailer_Master
    merged = df[["retailer_id", "preferred_language"]].merge(
        retailers[["retailer_id", "preferred_language"]], on="retailer_id", suffixes=("_pref", "_master"))
    mism = merged[merged.preferred_language_pref.notna()
                  & (merged.preferred_language_pref != merged.preferred_language_master)]
    if len(mism):
        report.add("language_mismatch", "WARNING", sheet,
                   f"Language differs from Retailer_Master for {', '.join(mism.retailer_id)}.", len(mism),
                   "Retailer_Preferences language used.")
    df["preferred_language"] = df["preferred_language"].fillna(
        df["retailer_id"].map(retailers.set_index("retailer_id")["preferred_language"]))
    return df.reset_index(drop=True)


def clean_history(df: pd.DataFrame, retailers: pd.DataFrame, products: pd.DataFrame,
                  report: DQReport) -> tuple[pd.DataFrame, str | None]:
    sheet = "Purchase_History"
    df = coerce_numeric(df, ["last_order_qty", "previous_order_qty", "avg_monthly_qty", "days_since_last_order"],
                        sheet, report)
    df["order_date"] = pd.to_datetime(df["order_date"], errors="coerce")
    df = drop_missing(df, ["transaction_id", "retailer_id", "sku_id", "last_order_qty", "avg_monthly_qty"],
                      sheet, report)

    for col, ref, label in [("retailer_id", retailers, "Retailer_Master"), ("sku_id", products, "Product_Master")]:
        orphan = ~df[col].isin(ref[col])
        if orphan.any():
            report.add("orphan_history", "ERROR", sheet,
                       f"{col} values not in {label}: {', '.join(sorted(df.loc[orphan, col].unique()))}.",
                       int(orphan.sum()), "Rows dropped.")
            df = df[~orphan]

    df = drop_duplicate_keys(df, ["transaction_id"], sheet, report)
    df = drop_duplicate_keys(df, ["retailer_id", "sku_id"], sheet, report, sort_by="order_date")

    zero_avg = int((df["avg_monthly_qty"] <= 0).sum())
    if zero_avg:
        report.add("zero_avg_qty", "WARNING", sheet, "Average monthly quantity of 0.", zero_avg,
                   "Kept; these SKUs will not be recommended.")

    # As-of date = Order_Date + Days_Since_Last_Order (should be one date for the whole snapshot)
    as_of = None
    valid = df["order_date"].notna() & df["days_since_last_order"].notna()
    if valid.any():
        implied = df.loc[valid, "order_date"] + pd.to_timedelta(df.loc[valid, "days_since_last_order"].astype(int), "D")
        as_of_ts = implied.mode().iloc[0]
        as_of = as_of_ts.date().isoformat()
        off = valid & (df["order_date"] + pd.to_timedelta(df["days_since_last_order"].fillna(0).astype(int), "D")
                       != as_of_ts)
        if off.any():
            report.add("days_since_inconsistent", "WARNING", sheet,
                       "Days_Since_Last_Order does not match Order_Date for the snapshot date.", int(off.sum()),
                       f"Recomputed from Order_Date against as-of date {as_of}.")
            df.loc[off, "days_since_last_order"] = (as_of_ts - df.loc[off, "order_date"]).dt.days
        no_days = df["days_since_last_order"].isna() & df["order_date"].notna()
        if no_days.any():
            df.loc[no_days, "days_since_last_order"] = (as_of_ts - df.loc[no_days, "order_date"]).dt.days
        report.add("as_of_date", "INFO", sheet,
                   f"Every Order_Date + Days_Since_Last_Order points to {as_of}: the data is a snapshot as of that date.",
                   0, "Scoring uses this as-of date instead of today's date.")

    df = drop_missing(df, ["days_since_last_order"], sheet, report)
    df["previous_order_qty"] = df["previous_order_qty"].fillna(df["last_order_qty"])
    df["order_date"] = df["order_date"].dt.date.astype("string")
    per_retailer = df.groupby("retailer_id").size()
    report.add("history_shape", "INFO", sheet,
               f"History is one summary row per retailer-SKU ({per_retailer.min()}-{per_retailer.max()} SKUs per "
               f"retailer), not a transaction log.", len(df), "Used as retailer-SKU buying profile.")
    return df.reset_index(drop=True), as_of


def clean_inventory(df: pd.DataFrame, products: pd.DataFrame, distributors: list[str],
                    report: DQReport) -> pd.DataFrame:
    sheet = "Distributor_Inventory"
    df = coerce_numeric(df, ["available_stock_units"], sheet, report)
    df = drop_missing(df, ["distributor_id", "sku_id", "available_stock_units"], sheet, report)

    orphan = ~df["sku_id"].isin(products["sku_id"])
    if orphan.any():
        report.add("orphan_inventory", "ERROR", sheet, "Inventory rows for unknown SKUs.", int(orphan.sum()),
                   "Rows dropped.")
        df = df[~orphan]

    df["last_updated"] = pd.to_datetime(df["last_updated"], errors="coerce").dt.date.astype("string")
    df = drop_duplicate_keys(df, ["distributor_id", "sku_id"], sheet, report, sort_by="last_updated")

    derived = df["available_stock_units"].astype(int).map(derive_stock_status)
    label = df["stock_status"].fillna("").str.strip().str.lower()
    mismatch = label != derived.str.lower()
    if mismatch.any():
        report.add("stock_status_mismatch", "ERROR", sheet,
                   "Stock_Status label disagrees with Available_Stock_Units.", int(mismatch.sum()),
                   "Status re-derived from units.")
    else:
        report.add("stock_status_rule", "INFO", sheet,
                   f"Stock_Status matches units exactly with rule 0=Out of stock, 1-{config.LOW_STOCK_MAX_UNITS}=Low "
                   f"stock, {config.LOW_STOCK_MAX_UNITS + 1}+=Available.", 0, "Rule adopted for status derivation.")
    df["stock_status"] = derived

    # Every distributor that serves a retailer should carry every SKU.
    full = pd.MultiIndex.from_product([sorted(distributors), sorted(products["sku_id"])],
                                      names=["distributor_id", "sku_id"]).to_frame(index=False)
    gaps = full.merge(df[["distributor_id", "sku_id"]], how="left", indicator=True)
    gaps = gaps[gaps["_merge"] == "left_only"].drop(columns="_merge")
    if len(gaps):
        report.add("inventory_gaps", "WARNING", sheet, "Distributor-SKU pairs with no inventory row.", len(gaps),
                   "Added as 0 units / Out of stock.")
        df = pd.concat([df, gaps.assign(available_stock_units=0, stock_status=STOCK_OUT, last_updated=pd.NA)],
                       ignore_index=True)

    oos = df[df["available_stock_units"] == 0]
    report.add("out_of_stock", "INFO", sheet,
               f"{len(oos)} distributor-SKU pairs are out of stock; "
               f"{int((df['stock_status'] == STOCK_LOW).sum())} are low stock.", len(oos),
               "Agent never offers out-of-stock SKUs; offers in-stock alternatives.")
    return df.reset_index(drop=True)


def clean_scenarios(df: pd.DataFrame, report: DQReport) -> pd.DataFrame:
    sheet = "Call_Scenarios"
    df = drop_missing(df, ["scenario_id"], sheet, report)
    df = drop_duplicate_keys(df, ["scenario_id"], sheet, report)
    nums = sorted(int(m.group()) for m in (re.search(r"\d+", s) for s in df["scenario_id"]) if m)
    if nums:
        gaps = sorted(set(range(1, max(nums) + 1)) - set(nums))
        if gaps:
            report.add("scenario_gaps", "INFO", sheet, f"Scenario IDs missing: {gaps}.", len(gaps), "None.")
    return df


def parse_readme(df: pd.DataFrame) -> dict[str, str]:
    """README sheet is two columns: rule name | description."""
    rules: dict[str, str] = {}
    if df is None or df.shape[1] < 2:
        return rules
    for key, value in df.iloc[:, :2].itertuples(index=False):
        if isinstance(key, str) and isinstance(value, str):
            rules[key.strip()] = value.strip()
    return rules


def check_readme_counts(rules: dict[str, str], actual: dict[str, int], report: DQReport) -> None:
    text = rules.get("Records")
    if not text:
        return
    # Most specific keywords first ("distributor-SKU inventory rows" must hit inventory, not SKUs).
    labels = {
        "inventory": "inventory_raw", "purchase": "purchase_history", "preference": "retailer_preferences",
        "scenario": "call_scenarios", "retailer": "retailers", "sku": "products",
    }
    for num, label in re.findall(r"([\d,]+)\s+([A-Za-z\- ]+)", text):
        expected = int(num.replace(",", ""))
        key = next((v for k, v in labels.items() if k in label.lower()), None)
        if key and key in actual and actual[key] != expected:
            report.add("readme_count_mismatch", "WARNING", "README",
                       f"README says {expected} {label.strip()}, workbook has {actual[key]}.",
                       abs(actual[key] - expected), "Workbook contents used; README count ignored.")


def business_observations(retailers: pd.DataFrame, prefs: pd.DataFrame, history: pd.DataFrame,
                          inventory: pd.DataFrame, report: DQReport) -> None:
    dnc = prefs[prefs["do_not_call"] == 1].merge(retailers[["retailer_id", "retailer_name"]], on="retailer_id")
    if len(dnc):
        names = ", ".join(f"{r.retailer_id} ({r.retailer_name})" for r in dnc.itertuples())
        report.add("do_not_call", "INFO", "Retailer_Preferences", f"Do-Not-Call retailers: {names}.", len(dnc),
                   "Excluded from the call list.")
        sample = dnc[dnc["retailer_name"].str.startswith("Sharma")]
        if len(sample):
            report.add("sample_retailer_dnc", "WARNING", "Retailer_Preferences",
                       f"{sample.iloc[0].retailer_id} {sample.iloc[0].retailer_name} - the retailer in the brief's "
                       "sample call - is flagged Do-Not-Call.", 1,
                       "Demo uses a callable retailer; the DNC block itself is shown as a feature.")

    joined = history.merge(retailers[["retailer_id", "distributor_id"]], on="retailer_id").merge(
        inventory, on=["distributor_id", "sku_id"], how="left")
    short = joined[joined["last_order_qty"] > joined["available_stock_units"].fillna(0)]
    if len(short):
        report.add("history_exceeds_stock", "INFO", "Purchase_History",
                   "Retailer-SKU pairs whose last order quantity exceeds current distributor stock.", len(short),
                   "Suggested quantities are capped at available stock (stock-constraint scenario is common).")


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def _write_table(conn: sqlite3.Connection, table: str, df: pd.DataFrame, columns: list[str]) -> None:
    data = df[columns].astype(object).where(df[columns].notna(), None)
    placeholders = ", ".join("?" for _ in columns)
    conn.executemany(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
                     data.itertuples(index=False, name=None))


def load(excel_path: Path | None = None, db_path: Path | None = None, *, reset: bool = False,
         write_report: bool = True, report_path: Path | None = None) -> LoadResult:
    excel_path = Path(excel_path or config.EXCEL_PATH)
    db_path = Path(db_path or config.DB_PATH)
    report = DQReport()
    raw = read_workbook(excel_path)

    products = clean_products(standardise(raw["Product_Master"], "Product_Master", report), report)
    retailers = clean_retailers(standardise(raw["Retailer_Master"], "Retailer_Master", report), report)
    prefs = clean_preferences(standardise(raw["Retailer_Preferences"], "Retailer_Preferences", report),
                              retailers, sorted(products["brand"].unique()), report)
    # Retailer_Preferences is the language source of truth.
    retailers["preferred_language"] = retailers["retailer_id"].map(
        prefs.set_index("retailer_id")["preferred_language"]).fillna(retailers["preferred_language"])
    history, as_of = clean_history(standardise(raw["Purchase_History"], "Purchase_History", report),
                                   retailers, products, report)
    inv_std = standardise(raw["Distributor_Inventory"], "Distributor_Inventory", report)
    inventory_raw_count = len(inv_std)
    distributor_ids = sorted(set(retailers["distributor_id"]) | set(inv_std["distributor_id"].dropna()))
    inventory = clean_inventory(inv_std, products, distributor_ids, report)
    scenarios = clean_scenarios(standardise(raw["Call_Scenarios"], "Call_Scenarios", report), report)
    rules = parse_readme(raw.get("README"))

    unserved = sorted(set(retailers["distributor_id"]) - set(inv_std["distributor_id"].dropna()))
    if unserved:
        report.add("distributor_without_inventory", "WARNING", "Retailer_Master",
                   f"Distributors with no inventory rows: {', '.join(unserved)}.", len(unserved),
                   "Their stock is treated as 0 for all SKUs.")

    inv_dates = inventory["last_updated"].dropna().unique()
    if len(inv_dates) == 1 and as_of and inv_dates[0] != as_of:
        report.add("snapshot_date_mismatch", "WARNING", "Distributor_Inventory",
                   f"Inventory snapshot ({inv_dates[0]}) differs from purchase-history as-of date ({as_of}).", 0,
                   "History as-of date used for recency.")

    counts = {
        "retailers": len(retailers), "products": len(products), "purchase_history": len(history),
        "inventory": len(inventory), "inventory_raw": inventory_raw_count,
        "retailer_preferences": len(prefs), "call_scenarios": len(scenarios),
        "distributors": len(distributor_ids),
    }
    check_readme_counts(rules, counts, report)
    business_observations(retailers, prefs, history, inventory, report)

    # --- write to SQLite ----------------------------------------------------
    conn = get_connection(db_path)
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            init_schema(conn, rebuild_master=True, reset_operational=reset)
            conn.executemany("INSERT INTO distributors (distributor_id) VALUES (?)", [(d,) for d in distributor_ids])
            _write_table(conn, "products", products,
                         ["sku_id", "brand", "product_name", "pack_size", "pack_size_value", "pack_size_unit",
                          "category", "mrp_inr", "billing_price_inr", "selling_unit", "moq_units", "display_name"])
            _write_table(conn, "retailers", retailers,
                         ["retailer_id", "retailer_name", "city", "state", "preferred_language", "outlet_type",
                          "retailer_segment", "is_rural", "distributor_id", "synthetic_contact_id",
                          "estimated_monthly_sales_inr"])
            _write_table(conn, "retailer_preferences", prefs,
                         ["retailer_id", "preferred_calling_window", "calling_window_start", "calling_window_end",
                          "preferred_language", "preferred_brands", "purchase_frequency_days",
                          "typical_order_value_inr", "cross_sell_opportunity", "do_not_call"])
            _write_table(conn, "purchase_history", history,
                         ["transaction_id", "retailer_id", "sku_id", "order_date", "last_order_qty",
                          "previous_order_qty", "avg_monthly_qty", "days_since_last_order"])
            _write_table(conn, "inventory", inventory,
                         ["distributor_id", "sku_id", "available_stock_units", "stock_status", "last_updated"])
            _write_table(conn, "call_scenarios", scenarios,
                         ["scenario_id", "scenario_name", "setup", "expected_behaviour", "pass_criteria"])
            conn.executemany("INSERT INTO data_rules (rule, description) VALUES (?, ?)", rules.items())
            conn.executemany(
                "INSERT INTO data_quality_issues (check_name, severity, sheet, detail, affected_count, resolution) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(i.check_name, i.severity, i.sheet, i.detail, i.affected_count, i.resolution) for i in report.issues])
            meta = {
                "as_of_date": as_of or "",
                "inventory_snapshot_date": inv_dates[0] if len(inv_dates) == 1 else "",
                "loaded_at": datetime.now().isoformat(timespec="seconds"),
                "source_file": excel_path.name,
                "record_counts": json.dumps(counts),
            }
            conn.executemany("INSERT INTO metadata (key, value) VALUES (?, ?)", meta.items())

            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise DataLoadError(f"Foreign-key violations after load: {[tuple(v) for v in violations][:5]}")
    finally:
        conn.close()

    result = LoadResult(db_path=db_path, as_of_date=as_of, counts=counts, report=report)
    if write_report:
        write_assumptions_doc(result, excel_path, report_path or (config.DOCS_DIR / "data_assumptions.md"))
    return result


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------
def _md(text: str) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def write_assumptions_doc(result: LoadResult, excel_path: Path, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = result.counts
    lines = [
        "# Data Assumptions & Data-Quality Report",
        "",
        f"_Generated by `python -m app.data_loader` on {datetime.now():%Y-%m-%d %H:%M} from `{excel_path.name}`._",
        "",
        "## Snapshot",
        "",
        f"- **Data as-of date:** {result.as_of_date or 'unknown'} (all recency calculations use this date)",
        f"- **SQLite database:** `{result.db_path.name}`",
        "",
        "| Table | Rows loaded |",
        "|---|---|",
        f"| retailers | {c['retailers']} |",
        f"| products (SKUs) | {c['products']} |",
        f"| purchase_history | {c['purchase_history']} |",
        f"| inventory (distributor x SKU) | {c['inventory']} |",
        f"| retailer_preferences | {c['retailer_preferences']} |",
        f"| distributors | {c['distributors']} |",
        f"| call_scenarios | {c['call_scenarios']} |",
        "",
        "## Assumptions applied by the system",
        "",
        *[f"{n}. {a}" for n, a in enumerate(ASSUMPTIONS, 1)],
        "",
        "## Data-quality findings",
        "",
        "Severity: **ERROR** = data was repaired or dropped, **WARNING** = suspicious and handled, "
        "**INFO** = observation that shapes agent behaviour.",
        "",
    ]
    for sev in ("ERROR", "WARNING", "INFO"):
        items = result.report.by_severity(sev)
        lines += [f"### {sev} ({len(items)})", ""]
        if not items:
            lines += ["None.", ""]
            continue
        lines += ["| Check | Sheet | Finding | Rows | Resolution |", "|---|---|---|---|---|"]
        lines += [f"| {_md(i.check_name)} | {_md(i.sheet)} | {_md(i.detail)} | {i.affected_count or ''} | "
                  f"{_md(i.resolution)} |" for i in items]
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def print_summary(result: LoadResult) -> None:
    r = result.report
    print(f"\n[OK] Loaded into {result.db_path}")
    print(f"     Data as-of date: {result.as_of_date}")
    for k, v in result.counts.items():
        if k != "inventory_raw":
            print(f"     {k:<22}{v:>6}")
    print(f"\nData-quality: {len(r.by_severity('ERROR'))} errors fixed, "
          f"{len(r.by_severity('WARNING'))} warnings, {len(r.by_severity('INFO'))} observations")
    for i in r.issues:
        if i.severity != "INFO":
            print(f"  [{i.severity}] {i.sheet}: {i.detail} -> {i.resolution}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Load the Marico synthetic workbook into SQLite.")
    parser.add_argument("--excel", type=Path, default=config.EXCEL_PATH, help="Path to the Excel workbook")
    parser.add_argument("--db", type=Path, default=config.DB_PATH, help="Path to the SQLite database")
    parser.add_argument("--reset", action="store_true", help="Also wipe operational tables (orders, callbacks, ...)")
    parser.add_argument("--no-report", action="store_true", help="Skip writing docs/data_assumptions.md")
    args = parser.parse_args(argv)
    try:
        result = load(args.excel, args.db, reset=args.reset, write_report=not args.no_report)
    except DataLoadError as exc:
        print(f"[FAILED] {exc}", file=sys.stderr)
        return 1
    print_summary(result)
    if not args.no_report:
        print(f"\nReport written to {config.DOCS_DIR / 'data_assumptions.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
