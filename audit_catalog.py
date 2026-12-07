"""Check a real archived/current notice pair with the pinned native selectors."""
from datetime import date
from pathlib import Path
import json
import sys
from zipfile import ZipFile

from catalog_review import evaluate_metadata, metadata_differences
from compare_notice_boundary import export_old_notice
from notice_recovery import unpack_observation

runtime_zip, old_zip, observation, scratch, output = map(Path, sys.argv[1:])
runtime = scratch / "review-runtime"
with ZipFile(runtime_zip) as bundle:
    bundle.extractall(runtime)
sys.path.insert(0, str(runtime))
from scripts.st_notice_refresh import _native, _precision_drift_only
from scripts.st_notice_incremental import verify_day

receipt = json.loads((observation / "notice-boundary.json").read_bytes())
boundary = date.fromisoformat(receipt["boundary_date"])
target = date.fromisoformat(receipt["target"])
old = scratch / "archived-boundary"
old.mkdir()
export_old_notice(old_zip, old)
fresh = scratch / "public-observation"
unpack_observation(observation / "notice-observations.zip", receipt["source_archive_sha256"],
                   fresh, boundary, target)
for folder in fresh.iterdir():
    verify_day(folder, folder.name)
previous = _native(old, boundary.isoformat())
current = _native(fresh / boundary.isoformat(), boundary.isoformat())
try:
    audit = evaluate_metadata(previous, current, _precision_drift_only)
except Exception:
    from microcap_top100_mom16_biweekly_live_v2_0 import freq_mod
    from scripts.st_notice_boundary_20261111 import _selectors
    for identity, fields in metadata_differences(previous, current).items():
        before, after = previous[identity], current[identity]
        print(identity, fields, before["title"], _selectors(before),
              _selectors(after), freq_mod.classify_st_notice_risk_actions(before["title"]))
    raise
output.write_text(json.dumps(audit, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
print(json.dumps(audit, indent=2, ensure_ascii=False))
