"""Recompute frozen scores, including the attempts that missed the target."""
from pathlib import Path
import json

from score import prediction_rows, score, sha256

ROOT = Path(__file__).resolve().parent
RUNS = {
    "initial": ("input", "v1"),
    "recheck": ("input", "v2"),
    "second": ("validation", "v2"),
    "regression-a": ("input", "v3"),
    "regression-b": ("validation", "v3"),
    "final": ("challenge", "v3"),
}


def check(value, description):
    if not value:
        raise ValueError(description)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def check_grade(name, group, version):
    base = ROOT / group
    src = ROOT.parent / group
    manifest = read(base / "manifest.json")
    inputs = manifest["inputs"]
    actual = {p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()}
    check(actual == set(inputs), f"Unexpected input set in {group}")
    for file, info in inputs.items():
        check(sha256((src / file).read_bytes()) == info["sha256"], f"Changed {group}/{file}")
    truth = (base / "truth.json").read_bytes()
    check(sha256(truth) == manifest["truth_sha256"], f"Changed truth for {group}")
    answer = json.loads(truth)["documents"]
    output = (ROOT / (name + ".csv")).read_bytes()
    result = {"prediction_sha256": sha256(output), **score(answer, prediction_rows(output))}
    check(json.loads(json.dumps(result)) == read(ROOT / (name + ".json")), f"Score differs for {name}")
    decision = "met" if result["contract_pass"] else "missed"
    counts = ", ".join(f"{k} {v['correct_clear']}/{v['eligible']}"
                       for k, v in result["families"].items())
    print(f"{name} / {version}: {counts} — target {decision}")


if __name__ == "__main__":
    for key, (folder, rev) in RUNS.items():
        check_grade(key, folder, rev)
    print("All six recorded scores reproduced. This checks archived predictions, without rerunning OCR.")
