"""Re-run the same files on one or more real API models. No network in reference mode."""
import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median
import time
import unicodedata

from .core import DEFAULT_MODEL, FIELDS, MAX_BYTES, PRICES, Problem, clean, digits, extract, validate_document

def canonical(key, value):
    value = clean(value or "")
    if key == "supply_number":
        return digits(value)
    if key == "postal_code":
        return value.replace(" ", "")
    return "".join(c for c in unicodedata.normalize("NFD", value.upper()) if unicodedata.category(c) != "Mn")

def compare(actual, expected):
    return {key: canonical(key, actual.get(key)) == canonical(key, expected.get(key)) for key in FIELDS}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("files", nargs="+", type=Path)
    p.add_argument("--models", nargs="+", choices=PRICES, default=[DEFAULT_MODEL])
    p.add_argument("--reference", type=Path, help="Reference results.json, manually annotated")
    p.add_argument("--output", type=Path, default=Path("live-results.json"))
    p.add_argument("--repeats", type=int, default=1)
    args = p.parse_args()
    if not 1 <= args.repeats <= 10:
        p.error("repeats must be between 1 and 10")
    if args.output.exists():
        p.error("output already exists; select a new name to preserve earlier runs")
    reference = {}
    if args.reference:
        reference = {r["file"]: r for r in json.loads(args.reference.read_text(encoding="utf-8"))["bills"]}
    runs = []
    def save():
        summary = {}
        for model in args.models:
            rows = [r for r in runs if r["model"] == model]
            hits = [r for r in rows if r["status"] == "ok"]
            scored = [r for r in rows if r.get("exact_match") is not None]
            lats = sorted(r["metrics"]["api_latency_seconds"] for r in hits if r.get("metrics") and r["metrics"]["api_latency_seconds"] is not None)
            eur = [r["metrics"]["cost"]["eur"] for r in rows if r.get("metrics") and r["metrics"].get("cost")]
            summary[model] = {
                "attempts": len(rows), "successful_extractions": len(hits), "scored_runs": len(scored),
                "field_exact_match_rate": sum(sum(r["exact_match"].values()) for r in scored)/(5*len(scored)) if scored else None,
                "document_exact_match_rate": sum(all(r["exact_match"].values()) for r in scored)/len(scored) if scored else None,
                "api_latency_p50_seconds": median(lats) if lats else None,
                "api_latency_p95_seconds": lats[math.ceil(.95*len(lats))-1] if lats else None,
                "cost_known_attempts":len(eur), "cost_known_total_eur":sum(eur) if eur else None,
                "mean_known_attempt_eur":sum(eur)/len(eur) if eur else None,
            }
        tmp = args.output.with_suffix(".tmp")
        tmp.write_text(json.dumps({"runs":runs,"summary":summary,"note":"Costs are calculated from returned usage and public rates. Unknown charges are not zero. Accuracy includes failed runs as incorrect when a matching reference exists."}, ensure_ascii=False,indent=2), encoding="utf-8")
        tmp.replace(args.output)
    for f in args.files:
        for rep in range(args.repeats):
            for model in args.models:
                begin = time.perf_counter()
                row = {"file": f.name, "model":model,"repeat":rep+1,"status":"failed","metrics":None,"exact_match":None}
                ref = reference.get(f.name)
                if ref:
                    row["reference_file_hash_match"] = False
                try:
                    with f.open("rb") as stream:
                        raw = stream.read(MAX_BYTES+1)
                    digest = hashlib.sha256(raw).hexdigest()
                    row["sha256"] = digest
                    if ref and ref.get("sha256") == digest:
                        row["reference_file_hash_match"] = True
                        row["exact_match"] = {k:False for k in FIELDS}
                    doc = validate_document(f.name, raw)
                    row["pages"] = doc.pages
                    result = extract(doc, model)
                    row.update(result, status="ok")
                    if row.get("reference_file_hash_match"):
                        row["exact_match"] = compare(result["fields"],ref["reference_fields"])
                except Problem as e:
                    row["error"] = str(e)
                    row["metrics"] = e.metrics
                except OSError:
                    row["error"] = "Could not read the selected file"
                row["end_to_end_seconds"] = round(time.perf_counter()-begin,3)
                runs.append(row)
                save()
                print(f"{f.name}: {model} -> {row['status']}")
    print("Saved",args.output)
    return 0 if all(r["status"]=="ok" for r in runs) else 1

if __name__=="__main__":
    raise SystemExit(main())
