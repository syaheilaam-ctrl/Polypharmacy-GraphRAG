# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Label review, step 3 (live DailyMed): downloads each candidate SPL and records every product presentation separately.
# Output: 03_Extracted_Evidence/spl_product_level_evidence_v1.csv and spl_product_level_errors_v1.csv.
"""
Build product-level DailyMed SPL evidence.

Reads:
  DataMapping/review/03_Extracted_Evidence/label_validation_unique_setids.csv

Writes new files (does not overwrite earlier evidence):
  DataMapping/review/03_Extracted_Evidence/spl_product_level_evidence_v1.csv
  DataMapping/review/03_Extracted_Evidence/spl_product_level_errors_v1.csv

Purpose:
  Preserve each manufacturedProduct presentation separately instead of
  aggregating every product presentation under a SetID.

IMPORTANT:
  This is an evidence-extraction script, not an automatic label approval tool.
  SPL documents vary in structure. Product-level fields are recorded with their
  XML scope so document-level fallback values are not mistaken for product-level
  values. Human verification remains required.
"""

import csv
import io
import time
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

HERE = Path(__file__).resolve().parent.parent / "03_Extracted_Evidence"
INPUT = HERE / "label_validation_unique_setids.csv"
OUTPUT = HERE / "spl_product_level_evidence_v1.csv"
ERRORS = HERE / "spl_product_level_errors_v1.csv"

API = "https://dailymed.nlm.nih.gov/dailymed/services/v2/spls/"
ZIP = "https://dailymed.nlm.nih.gov/dailymed/downloadzipfile.cfm?setId="
NS_URI = "urn:hl7-org:v3"
NS = {"h": NS_URI}


def lname(tag):
    """Return an XML local tag name. Callers pass element.tag (a string)."""
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def txt(node):
    return " ".join(" ".join(node.itertext()).split()) if node is not None else ""


def attr(node, key):
    return (node.get(key) or "").strip() if node is not None else ""


def descendants_excluding_nested_products(node):
    """Yield descendants, but do not cross into a nested manufacturedProduct."""
    for child in list(node):
        yield child
        if lname(child.tag) != "manufacturedProduct":
            yield from descendants_excluding_nested_products(child)


def get_nodes(node, wanted):
    return [x for x in descendants_excluding_nested_products(node) if lname(x.tag) in wanted]


def unique_values(values):
    seen = set()
    result = []
    for value in values:
        value = (value or "").strip()
        if value and value not in seen:
            seen.add(value)
            result.append(value)
    return result


def code_display(nodes):
    values = []
    for node in nodes:
        value = attr(node, "displayName") or attr(node, "code")
        if value:
            values.append(value)
    return " | ".join(unique_values(values))


def classification(class_code):
    code = (class_code or "").strip().upper()
    if code in {"ACTIB", "ACTIM", "ACTIR"}:
        return "ACTIVE"
    if code == "IACT":
        return "INACTIVE"
    if code == "CNTM":
        return "CONTAMINANT"
    return "UNCLASSIFIED"


def ingredient_name(ingredient_node):
    # Prefer the name under ingredientSubstance, avoiding unrelated names.
    substance_nodes = [
        x for x in descendants_excluding_nested_products(ingredient_node)
        if lname(x.tag) == "ingredientSubstance"
    ]
    for substance in substance_nodes:
        for child in descendants_excluding_nested_products(substance):
            if lname(child.tag) == "name" and txt(child):
                return txt(child)
    # Fallback for SPL variants with a direct name.
    for child in descendants_excluding_nested_products(ingredient_node):
        if lname(child.tag) == "name" and txt(child):
            return txt(child)
    return ""


def strength_parts(ingredient_node):
    quantities = [
        x for x in descendants_excluding_nested_products(ingredient_node)
        if lname(x.tag) == "quantity"
    ]
    if not quantities:
        return "", ""
    quantity = quantities[0]
    numerator = denominator = ""
    for child in descendants_excluding_nested_products(quantity):
        if lname(child.tag) == "numerator":
            numerator = " ".join(
                x for x in (attr(child, "value"), attr(child, "unit")) if x
            )
        elif lname(child.tag) == "denominator":
            denominator = " ".join(
                x for x in (attr(child, "value"), attr(child, "unit")) if x
            )
    return numerator, denominator


def get_ingredient_records(product_node):
    records = []
    for node in get_nodes(product_node, {"ingredient", "activeIngredient"}):
        name = ingredient_name(node)
        if not name:
            continue
        numerator, denominator = strength_parts(node)
        class_code = attr(node, "classCode")
        records.append({
            "ingredient_name": name,
            "ingredient_class_code": class_code,
            "ingredient_classification": classification(class_code),
            "ingredient_element": lname(node),
            "ingredient_numerator": numerator,
            "ingredient_denominator": denominator,
        })
    # Avoid duplicate identical XML ingredient rows within this product node.
    deduped = []
    seen = set()
    for record in records:
        key = tuple(record.values())
        if key not in seen:
            seen.add(key)
            deduped.append(record)
    return deduped


def product_nodes(root):
    return [x for x in root.iter() if lname(x.tag) == "manufacturedProduct"]


def product_metadata(node):
    descendants = list(descendants_excluding_nested_products(node))
    names = unique_values(
        txt(x) for x in descendants
        if lname(x.tag) == "name" and txt(x)
    )
    forms = unique_values(
        attr(x, "displayName") or attr(x, "code")
        for x in descendants if lname(x.tag) == "formCode"
    )
    routes = unique_values(
        attr(x, "displayName") or attr(x, "code")
        for x in descendants if lname(x.tag) == "routeCode"
    )
    # Capture product/material identifiers where present.
    identifiers = []
    for x in descendants:
        if lname(x.tag) == "id":
            root_id = attr(x, "root")
            ext = attr(x, "extension")
            if root_id or ext:
                identifiers.append(":".join(z for z in (root_id, ext) if z))
    return {
        "product_names": " | ".join(names),
        "product_form": " | ".join(forms),
        "product_route": " | ".join(routes),
        "product_identifiers": " | ".join(unique_values(identifiers)),
    }


def fetch_xml(session, setid):
    api_url = API + quote(setid, safe="") + ".xml"
    response = session.get(api_url, timeout=(20, 90))
    if response.status_code == 200 and response.content.lstrip().startswith(b"<"):
        return response.content, "API_XML", api_url

    zip_url = ZIP + quote(setid, safe="")
    response = session.get(zip_url, timeout=(20, 120))
    response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        xml_files = [
            n for n in archive.namelist()
            if n.lower().endswith(".xml")
        ]
        if not xml_files:
            raise RuntimeError(
                f"API returned HTTP {response.status_code}; ZIP has no XML"
            )
        filename = max(
            xml_files,
            key=lambda n: archive.getinfo(n).file_size
        )
        return archive.read(filename), "ZIP_FALLBACK", zip_url


def extract_document_metadata(root):
    # Document-level fallback is explicitly labeled as such in output.
    routes = unique_values(
        attr(x, "displayName") or attr(x, "code")
        for x in root.iter() if lname(x.tag) == "routeCode"
    )
    forms = unique_values(
        attr(x, "displayName") or attr(x, "code")
        for x in root.iter() if lname(x.tag) == "formCode"
    )
    manufacturers = unique_values(
        txt(x) for x in root.iter()
        if lname(x.tag) == "name"
        and any(lname(a) == "representedOrganization" for a in [])
    )
    # Directly locate organization names.
    for org in [x for x in root.iter() if lname(x.tag) == "representedOrganization"]:
        for child in org.iter():
            if lname(child.tag) == "name" and txt(child):
                manufacturers.append(txt(child))
    return {
        "document_routes": " | ".join(routes),
        "document_forms": " | ".join(forms),
        "manufacturers": " | ".join(unique_values(manufacturers)),
    }


def parse_spl(root, source, method, url):
    spl_id = next((x for x in root.iter() if lname(x.tag) == "id"), None)
    version = next((x for x in root.iter() if lname(x.tag) == "versionNumber"), None)
    effective = next((x for x in root.iter() if lname(x.tag) == "effectiveTime"), None)
    doc = extract_document_metadata(root)

    products = product_nodes(root)
    if not products:
        products = [root]

    rows = []
    for index, product in enumerate(products, 1):
        meta = product_metadata(product) if lname(product.tag) == "manufacturedProduct" else {
            "product_names": "", "product_form": "", "product_route": "",
            "product_identifiers": ""
        }
        ingredients = get_ingredient_records(product)
        if not ingredients:
            ingredients = [{
                "ingredient_name": "",
                "ingredient_class_code": "",
                "ingredient_classification": "UNCLASSIFIED",
                "ingredient_element": "",
                "ingredient_numerator": "",
                "ingredient_denominator": "",
            }]

        route_scope = "PRODUCT" if meta["product_route"] else (
            "DOCUMENT_FALLBACK" if doc["document_routes"] else "NOT_FOUND"
        )
        form_scope = "PRODUCT" if meta["product_form"] else (
            "DOCUMENT_FALLBACK" if doc["document_forms"] else "NOT_FOUND"
        )

        for ing in ingredients:
            rows.append({
                "drugbank_id": source.get("drugbank_id", ""),
                "drug_name": source.get("drug_name", ""),
                "setid": source.get("setid", ""),
                "candidate_titles": source.get("titles", ""),
                "spl_record_id": attr(spl_id, "root"),
                "spl_version": txt(version),
                "spl_effective_time": txt(effective),
                "product_node_index": index,
                "product_xml_element": lname(product.tag),
                "product_identifiers": meta["product_identifiers"],
                "product_names": meta["product_names"],
                "product_form": meta["product_form"] or doc["document_forms"],
                "product_form_scope": form_scope,
                "product_route": meta["product_route"] or doc["document_routes"],
                "product_route_scope": route_scope,
                "ingredient_name": ing["ingredient_name"],
                "ingredient_class_code": ing["ingredient_class_code"],
                "ingredient_classification": ing["ingredient_classification"],
                "ingredient_element": ing["ingredient_element"],
                "ingredient_numerator": ing["ingredient_numerator"],
                "ingredient_denominator": ing["ingredient_denominator"],
                "manufacturers": doc["manufacturers"],
                "retrieval_method": method,
                "source_url": url,
                "review_status": "HUMAN_REVIEW_REQUIRED",
            })
    return rows


def main():
    if not INPUT.exists():
        raise SystemExit(f"Missing input file: {INPUT}")

    with INPUT.open(newline="", encoding="utf-8-sig") as f:
        source_rows = list(csv.DictReader(f))

    unique = {}
    for row in source_rows:
        setid = (row.get("setid") or "").strip()
        if setid:
            unique.setdefault(setid, row)

    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=frozenset(["GET"]),
        respect_retry_after_header=True,
    )
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 Chrome/124.0 Safari/537.36"
        )
    })

    evidence, errors = [], []
    total = len(unique)

    for number, (setid, source) in enumerate(unique.items(), 1):
        try:
            content, method, url = fetch_xml(session, setid)
            root = ET.fromstring(content)
            rows = parse_spl(root, source, method, url)
            evidence.extend(rows)
            print(
                f"[{number}/{total}] SUCCESS "
                f"{source.get('drug_name', '')} "
                f"SetID={setid} product-level rows={len(rows)}"
            )
        except Exception as exc:
            errors.append({
                "drugbank_id": source.get("drugbank_id", ""),
                "drug_name": source.get("drug_name", ""),
                "setid": setid,
                "error": str(exc),
            })
            print(f"[{number}/{total}] ERROR {setid}: {exc}")
        time.sleep(0.4)

    fields = [
        "drugbank_id", "drug_name", "setid", "candidate_titles",
        "spl_record_id", "spl_version", "spl_effective_time",
        "product_node_index", "product_xml_element", "product_identifiers",
        "product_names", "product_form", "product_form_scope",
        "product_route", "product_route_scope",
        "ingredient_name", "ingredient_class_code",
        "ingredient_classification", "ingredient_element",
        "ingredient_numerator", "ingredient_denominator",
        "manufacturers", "retrieval_method", "source_url", "review_status",
    ]
    with OUTPUT.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(evidence)

    with ERRORS.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f, fieldnames=["drugbank_id", "drug_name", "setid", "error"]
        )
        writer.writeheader()
        writer.writerows(errors)

    active = sum(r["ingredient_classification"] == "ACTIVE" for r in evidence)
    inactive = sum(r["ingredient_classification"] == "INACTIVE" for r in evidence)
    contaminant = sum(r["ingredient_classification"] == "CONTAMINANT" for r in evidence)
    unknown = sum(r["ingredient_classification"] == "UNCLASSIFIED" for r in evidence)

    print("\nProduct-level extraction finished.")
    print("Unique SetIDs:", total)
    print("Evidence rows:", len(evidence))
    print("Active rows:", active)
    print("Inactive rows:", inactive)
    print("Contaminant rows:", contaminant)
    print("Unclassified rows:", unknown)
    print("Failed SetIDs:", len(errors))
    print("Evidence file:", OUTPUT)
    print("Error file:", ERRORS)
    print("No labels were automatically approved.")


if __name__ == "__main__":
    main()
