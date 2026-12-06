# Group: Syaheila Abd Majid, Sayan Pramanik, Muchen Qi, Kamya Kanara.
# Pipeline role: Label review, step 4 (offline): triages the product-level evidence (combination products, salts, strengths) for the human reviewer.
# Output: 03_Extracted_Evidence/automated_product_investigation_v2.csv, automated_drug_summary_v2.csv, automated_investigation_v2_run.json.
"""
Improved product-level SPL investigator (v2).

Run from project root:
    python DataMapping/review/01_Scripts/automated_label_investigator_v2.py

Reads the existing SPL product-level evidence CSV; no network calls.
Outputs three new CSV/JSON files beside the source evidence.
Never modifies source files or human decisions. No automatic approvals.
"""
from pathlib import Path
from datetime import datetime, timezone
import json, re, sys
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
REVIEW = ROOT / "DataMapping" / "review"
SOURCE = REVIEW / "03_Extracted_Evidence" / "spl_product_level_evidence_v1.csv"
OUT = REVIEW / "03_Extracted_Evidence"

# Explicit synonym/salt mappings. These are transparent matching rules, not
# a claim that all salts, strengths, or formulations are clinically equivalent.
ALIASES = {
    "Apixaban": {"APIXABAN"},
    "Fosinopril": {"FOSINOPRIL", "FOSINOPRIL SODIUM"},
    "Rotigotine": {"ROTIGOTINE"},
    "Lepirudin": {"LEPIRUDIN"},
    "Warfarin": {"WARFARIN", "WARFARIN SODIUM"},
    "Rivaroxaban": {"RIVAROXABAN"},
    "Dabigatran etexilate": {"DABIGATRAN ETEXILATE", "DABIGATRAN ETEXILATE MESYLATE"},
    "Edoxaban": {"EDOXABAN", "EDOXABAN TOSYLATE"},
    "Clopidogrel": {"CLOPIDOGREL", "CLOPIDOGREL BISULFATE"},
    "Ticagrelor": {"TICAGRELOR"},
    "Acetylsalicylic acid": {"ACETYLSALICYLIC ACID", "ASPIRIN"},
    "Lisinopril": {"LISINOPRIL"},
    "Ramipril": {"RAMIPRIL"},
    "Spironolactone": {"SPIRONOLACTONE"},
    "Furosemide": {"FUROSEMIDE"},
    "Digoxin": {"DIGOXIN"},
    "Amiodarone": {"AMIODARONE", "AMIODARONE HYDROCHLORIDE", "AMIODARONE HCL"},
    "Metoprolol": {"METOPROLOL", "METOPROLOL SUCCINATE", "METOPROLOL TARTRATE"},
    "Diltiazem": {"DILTIAZEM", "DILTIAZEM HCL", "DILTIAZEM HYDROCHLORIDE"},
    "Atorvastatin": {"ATORVASTATIN", "ATORVASTATIN CALCIUM",
                     "ATORVASTATIN CALCIUM TRIHYDRATE",
                     "ATORVASTATIN CALCIUM PROPYLENE GLYCOL SOLVATE"},
}

PATIENT = {
    "Apixaban": {"strength_mg": [5.0], "form_terms": ["TABLET"], "route_terms": ["ORAL"],
                 "context": "P001/P002/P003: 5 mg oral twice daily"},
    "Fosinopril": {"strength_mg": [10.0, 20.0, 40.0], "form_terms": ["TABLET"], "route_terms": ["ORAL"],
                   "context": "P001: 20 mg oral daily; P002: 40 mg oral daily; P003: 10 mg oral daily"},
    "Rotigotine": {"strength_mg": [4.0], "denominator_terms": ["24 H"], "form_terms": ["PATCH"],
                   "route_terms": ["TRANSDERMAL"], "context": "P001: 4 mg/24 h transdermal patch daily"},
    "Lepirudin": {"strength_mg": [], "form_terms": ["INJECTION"], "route_terms": ["INTRAVENOUS"],
                  "context": "P003: 0.1 mg/kg IV continuous infusion"},
}

def norm(s):
    return re.sub(r"[^A-Z0-9]+", " ", str(s or "").upper()).strip()

def vals(series):
    out=[]
    for v in series.dropna().astype(str):
        for x in v.split("|"):
            x=x.strip()
            if x and x.lower() not in {"nan","none"}: out.append(x)
    return sorted(set(out))

def parse_amounts(series):
    out=[]
    for v in series.dropna().astype(str):
        m=re.search(r"(\d+(?:\.\d+)?)\s*(mg|g|mcg|ug|µg)\b", v, re.I)
        if m:
            n=float(m.group(1)); unit=m.group(2).lower()
            if unit=="g": n*=1000
            elif unit in {"mcg","ug","µg"}: n/=1000
            out.append((n,"mg",v))
    return out

def main():
    if not SOURCE.exists():
        raise FileNotFoundError(f"Cannot find input evidence: {SOURCE}")
    df=pd.read_csv(SOURCE,dtype=str,low_memory=False).fillna("")
    required={"drugbank_id","drug_name","setid","product_node_index","ingredient_name",
              "ingredient_classification","ingredient_numerator","ingredient_denominator",
              "product_form","product_form_scope","product_route","product_route_scope",
              "source_url","spl_record_id"}
    missing=required-set(df.columns)
    if missing: raise ValueError("Missing columns: "+", ".join(sorted(missing)))

    rows=[]
    group_cols=["drugbank_id","drug_name","setid","product_node_index"]
    for key,g in df.groupby(group_cols,dropna=False,sort=True):
        did,drug,setid,node=key
        active=g[g["ingredient_classification"].str.upper().eq("ACTIVE")]
        active_names=sorted(set(norm(x) for x in active["ingredient_name"] if x.strip()))
        alias_set={norm(x) for x in ALIASES.get(drug,{norm(drug)})}
        matched=[x for x in active_names if x in alias_set]
        other=[x for x in active_names if x not in alias_set]
        forms=vals(g["product_form"]); form_scopes=vals(g["product_form_scope"])
        routes=vals(g["product_route"]); route_scopes=vals(g["product_route_scope"])
        names=vals(g["product_names"])
        strengths=parse_amounts(active["ingredient_numerator"])
        strength_values=sorted(set(x[0] for x in strengths))
        denoms=sorted(set(norm(x) for x in active["ingredient_denominator"] if x.strip()))
        ingredient_text="; ".join(sorted(set(active["ingredient_name"].dropna().astype(str))))
        status="UNCERTAIN_NO_ACTIVE_INGREDIENT"
        reason="No ingredient is classified ACTIVE for this product node in the extracted SPL evidence. Do not infer from the document title."
        flags=[]
        if matched and other:
            status="REJECT_COMBINATION_FOR_SINGLE_INGREDIENT"
            reason="Target ingredient is present, but other active ingredient(s) are also present: "+", ".join(other)
            flags.append("MULTIPLE_ACTIVE_INGREDIENTS")
        elif matched:
            status="TARGET_INGREDIENT_MATCH_REVIEW"
            reason="Classified ACTIVE ingredient matches the shortlist drug or an explicitly configured synonym/salt name. Verify exact product strength, form, route and SPL label before approval."
        elif active_names:
            status="REJECT_TARGET_INGREDIENT_MISMATCH"
            reason="Classified ACTIVE ingredient(s) do not match the shortlist drug or its configured aliases: "+", ".join(active_names)
        else:
            flags.append("NO_ACTIVE_CLASSIFICATION")

        if any("CONTAMINANT" in x.upper() for x in g["ingredient_classification"]):
            flags.append("CONTAMINANT_CLASS_PRESENT")
        if any("UNCLASSIFIED" in x.upper() for x in g["ingredient_classification"]):
            flags.append("UNCLASSIFIED_INGREDIENT_PRESENT")
        if any("DOCUMENT_FALLBACK" in x.upper() for x in form_scopes):
            flags.append("FORM_DOCUMENT_FALLBACK")
        if any("DOCUMENT_FALLBACK" in x.upper() for x in route_scopes):
            flags.append("ROUTE_DOCUMENT_FALLBACK")
        form_product="PRODUCT" in [x.upper() for x in form_scopes]
        route_product="PRODUCT" in [x.upper() for x in route_scopes]

        patient=PATIENT.get(drug)
        patient_result="NOT_APPLICABLE_NO_PATIENT_MEDICATION_CONTEXT"
        patient_reason="No patient-specific medication details were supplied for this shortlisted drug."
        if patient and matched:
            target_strengths=set(patient.get("strength_mg",[]))
            found_strengths=set(strength_values)
            strength_match=bool(target_strengths & found_strengths) if target_strengths else None
            form_match=any(any(term in f.upper() for term in patient.get("form_terms",[])) for f in forms)
            route_match=any(any(term in r.upper() for term in patient.get("route_terms",[])) for r in routes)
            denom_match=True
            if patient.get("denominator_terms"):
                denom_match=any(any(term in d for term in patient["denominator_terms"]) for d in denoms)
            is_kit = any("KIT" in f.upper() for f in forms)
            if is_kit:
                patient_result="PATIENT_KIT_PRESENTATION_REQUIRES_MANUAL_REVIEW"
            elif not strength_match:
                patient_result="PATIENT_STRENGTH_NOT_CONFIRMED"
            elif not form_match:
                patient_result="PATIENT_FORM_NOT_CONFIRMED"
            elif not route_match:
                patient_result="PATIENT_ROUTE_NOT_CONFIRMED"
            elif not denom_match:
                patient_result="PATIENT_STRENGTH_DENOMINATOR_NOT_CONFIRMED"
            elif not form_product or not route_product:
                patient_result="PATIENT_STRENGTH_FORM_ROUTE_VALUES_MATCH_BUT_SCOPE_INCOMPLETE"
            else:
                patient_result="PATIENT_STRENGTH_FORM_ROUTE_MATCH_CANDIDATE"
            patient_reason=(
                f"Patient context: {patient['context']}. "
                f"Extracted strengths mg={strength_values}; forms={forms}; routes={routes}. "
                f"Form product-level={form_product}; route product-level={route_product}. "
                "This is a candidate comparison, not clinical approval."
            )
            flags.append("PATIENT_CONTEXT_COMPARED")

        source_urls=sorted(set(g["source_url"].dropna().astype(str))-{""})
        spl_ids=sorted(set(g["spl_record_id"].dropna().astype(str))-{""})
        rows.append({
            "drugbank_id":did,"drug_name":drug,"setid":setid,"product_node_index":node,
            "spl_record_ids":"; ".join(spl_ids),
            "active_ingredient_names":ingredient_text,
            "active_strengths_original":"; ".join(sorted(set(active["ingredient_numerator"].dropna().astype(str)))),
            "active_strengths_normalized_mg":"; ".join(map(str,strength_values)),
            "active_ingredient_denominators":"; ".join(sorted(set(active["ingredient_denominator"].dropna().astype(str)))),
            "product_form":"; ".join(forms),"product_form_scope":"; ".join(form_scopes),
            "product_route":"; ".join(routes),"product_route_scope":"; ".join(route_scopes),
            "product_names":"; ".join(names),
            "ingredient_triage":status,"triage_reason":reason,
            "patient_match_triage":patient_result,"patient_match_reason":patient_reason,
            "review_flags":"; ".join(sorted(set(flags))),
            "official_spl_source_urls":"; ".join(source_urls),
            "human_final_decision":"","human_final_reason":"",
        })

    out=pd.DataFrame(rows)
    summary=[]
    all_drugs=sorted(set(df["drug_name"])|{"Lepirudin"})
    for drug in all_drugs:
        sub=out[out.drug_name.eq(drug)]
        summary.append({
            "drug_name":drug,
            "product_nodes":len(sub),
            "target_ingredient_match_review":int(sub.ingredient_triage.eq("TARGET_INGREDIENT_MATCH_REVIEW").sum()),
            "combination_product_rejections":int(sub.ingredient_triage.eq("REJECT_COMBINATION_FOR_SINGLE_INGREDIENT").sum()),
            "target_ingredient_mismatch_rejections":int(sub.ingredient_triage.eq("REJECT_TARGET_INGREDIENT_MISMATCH").sum()),
            "no_active_ingredient_uncertain":int(sub.ingredient_triage.eq("UNCERTAIN_NO_ACTIVE_INGREDIENT").sum()),
            "patient_match_candidates":int(sub.patient_match_triage.eq("PATIENT_STRENGTH_FORM_ROUTE_MATCH_CANDIDATE").sum()),
            "patient_scope_incomplete":int(sub.patient_match_triage.eq("PATIENT_STRENGTH_FORM_ROUTE_VALUES_MATCH_BUT_SCOPE_INCOMPLETE").sum()),
            "route_document_fallback_nodes":int(sub.product_route_scope.str.contains("DOCUMENT_FALLBACK",case=False,na=False).sum()),
            "form_document_fallback_nodes":int(sub.product_form_scope.str.contains("DOCUMENT_FALLBACK",case=False,na=False).sum()),
            "note":"Triage only; no label is automatically approved."
        })

    OUT.mkdir(parents=True,exist_ok=True)
    product_path=OUT/"automated_product_investigation_v2.csv"
    summary_path=OUT/"automated_drug_summary_v2.csv"
    manifest_path=OUT/"automated_investigation_v2_run.json"
    out.to_csv(product_path,index=False)
    pd.DataFrame(summary).to_csv(summary_path,index=False)
    manifest={
        "generated_at_utc":datetime.now(timezone.utc).isoformat(),
        "input":str(SOURCE.relative_to(ROOT)),
        "source_rows":len(df),"product_nodes":len(out),
        "drugs_with_extracted_nodes":int(df.drug_name.nunique()),
        "shortlisted_drugs_expected":20,
        "alias_rules":{k:sorted(v) for k,v in ALIASES.items()},
        "limitations":[
            "No automatic KEEP/approval decision is made.",
            "Synonym and salt matching uses the explicit ALIASES table; reviewers should validate aliases.",
            "Salt matching does not imply strength equivalence or clinical interchangeability.",
            "Patient medication comparison is configured only for Apixaban, Fosinopril, Rotigotine and Lepirudin.",
            "Route/form scope must be PRODUCT to count as product-level evidence; DOCUMENT_FALLBACK remains flagged.",
            "No ACTIVE-classified ingredient remains uncertain even if the SPL title contains the drug name.",
            "This is evidence triage, not a clinical safety assessment."
        ],
        "outputs":[str(product_path.relative_to(ROOT)),str(summary_path.relative_to(ROOT))]
    }
    manifest_path.write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    print("V2 INVESTIGATION COMPLETE")
    print(f"Source evidence rows: {len(df)}")
    print(f"Product nodes: {len(out)}")
    print("\nIngredient triage:")
    print(out.ingredient_triage.value_counts().to_string())
    print("\nPatient medication comparison:")
    print(out.patient_match_triage.value_counts().to_string())
    print("\nSummary:")
    print(pd.DataFrame(summary).to_string(index=False))
    print("\nCreated:",product_path)
    print("Created:",summary_path)
    print("Created:",manifest_path)
    print("No source or human decision files were changed.")

if __name__=="__main__":
    try: main()
    except Exception as e:
        print("ERROR:",e,file=sys.stderr)
        raise
