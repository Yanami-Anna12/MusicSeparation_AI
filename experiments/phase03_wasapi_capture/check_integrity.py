"""Verify the pre-experiment file manifest without modifying original files."""
import hashlib
import json
from pathlib import Path


def main():
    experiment = Path(__file__).resolve().parent
    project = experiment.parents[1]
    output = experiment / "output"
    before = json.loads((output/"integrity_before.json").read_text(encoding="utf8"))
    after = {}
    for name in before:
        path = project/name
        if path.is_file():
            with path.open("rb") as handle:
                after[name] = hashlib.file_digest(handle,"sha256").hexdigest()
    missing = sorted(set(before)-set(after))
    changed = [name for name in after if after[name] != before[name]]
    original_roots = ["scripts","web","launcher","models","runtime","tools","docs"]
    current = {str(p.relative_to(project)) for name in original_roots for p in (project/name).rglob("*") if p.is_file()}
    current.update(str(p.relative_to(project)) for p in project.iterdir() if p.is_file())
    added = sorted(current-set(before))
    result = {"status":"PASS" if not (missing or changed or added) else "FAIL",
              "before_count":len(before),"after_count":len(after),"missing":missing,"changed":changed,"added":added}
    (output/"integrity_after.json").write_text(json.dumps(after,indent=2),encoding="utf8")
    (output/"integrity_comparison.json").write_text(json.dumps(result,indent=2),encoding="utf8")
    print(json.dumps(result,ensure_ascii=True))
    return 0 if result["status"]=="PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
