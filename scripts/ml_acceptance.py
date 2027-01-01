"""Synthetic DOCX acceptance. Run as python -m scripts.ml_acceptance from the repository root."""
import argparse
import csv
from dataclasses import dataclass
from io import BytesIO
import json
from os import environ
from pathlib import Path
from statistics import median
from time import monotonic, sleep
from unittest.mock import patch

from backend.core.rule_catalog import load_catalog
from backend.core.semantic_analysis import CombinedAnalyzer
from backend.domain.check import DocumentProfile
from backend.http import create_app
from backend.infrastructure.docx_analyzer import DocxAnalyzer
from backend.infrastructure.language_rules import LanguageAnalyzer, VERSION as LOCAL_VERSION, detect
from backend.infrastructure.local_semantic import DEFAULT_MODEL, LocalSemanticService, OllamaClient
from backend.tests.rule_fixtures import semantic_example, tech_spec, user_guide

VERSION = "2027-01-01.1"
GUIDE, SPEC = "user-guide", "tech-spec"
CODE = {"R01", "R02", "R03"}
LANGUAGE = {"R06", "R08"}
MISSING = "doccheck-unavailable:acceptance"
URL = "/api/v1/checks"


@dataclass(frozen=True)
class Case:
    name: str
    profile: str
    content: bytes
    expected: str = ""


def cases():
    yield Case("T1", SPEC, tech_spec(size=10, referenced=True))
    yield Case("T2", SPEC, tech_spec(size=12, referenced=True, direct=True), "R02:t1-r1-c1")
    yield Case("T3", SPEC, tech_spec(size=10, referenced=False), "R03:t1")
    yield Case("T4", SPEC, tech_spec(size=12, referenced=False), "R02:t1-r1-c1 R03:t1")
    yield Case("G1", GUIDE, user_guide(fully_bold=True), "R06:p1")
    yield Case("G2", GUIDE, user_guide(fully_bold=False), "R01:p1 R06:p1")
    for name, profile, text, expected in (
        ("S1", GUIDE, "Нажмите кнопку Сохранить", "R06:p1"),
        ("S2", GUIDE, "формирование формы", "R08:p1"),
        ("S3", GUIDE, "Следует открыть раздел", ""),
        ("S4", GUIDE, "Нажмите кнопку Сохранить", "R01:p1 R06:p2"),
        ("S5", GUIDE, "В окне появляется сообщение «Нажмите кнопку Сохранить».", ""),
        ("S6", SPEC, "В меню есть команда «Формирование формы».", ""),
        ("S7", GUIDE, "Перед отправкой проверьте дату платежа.", "R06:p1"),
        ("S8", GUIDE, "Перед отправкой следует проверить дату платежа.", ""),
        ("S9", SPEC, "Запись хранится в в журнале операций.", "R08:p1"),
        ("S10", SPEC, "Запись хранится в журнале операций.", ""),
        ("S11", GUIDE, "Переходим к следующему шагу.", ""),
        ("S12", GUIDE, "Выберите строку строку в списке.", "R06:p1 R08:p1"),
    ):
        yield Case(name, profile, semantic_example(text, formatting_error=name == "S4"), expected)


def api_client(catalog, model=None, *, local=True):
    docx = DocxAnalyzer()
    analyzer = docx
    if model is not None:
        analyzer = CombinedAnalyzer(
            docx, docx, LocalSemanticService(catalog, model),
            {p: frozenset(catalog.agent_rules(p)) for p in DocumentProfile},
            catalog_version=catalog.version,
        )
    if local:
        analyzer = LanguageAnalyzer(analyzer, catalog)
    with patch.dict(environ, {"DOCCHECK_DB": ""}):
        return create_app(analyzer=analyzer).test_client()


def upload(client, case):
    start = monotonic()
    response = client.post(URL, data={
        "profile": case.profile, "file": (BytesIO(case.content), case.name + ".docx"),
    })
    if response.status_code != 202:
        raise RuntimeError((case.name, response.status_code))
    url = f"{URL}/{response.json['checkId']}"
    while monotonic() - start < 100:
        status = client.get(url).json["status"]
        if status == "completed":
            break
        if status == "failed":
            raise RuntimeError(f"Failed check: {case.name}")
        sleep(0.01)
    else:
        raise TimeoutError(case.name)
    report = client.get(url + "/result").json
    elapsed = round((monotonic() - start) * 1000, 1)
    blocks = report["document"]["blocks"]
    anchors = {block["id"] for block in blocks}
    anchors.update(cell["id"] for b in blocks for row in b["rows"] for cell in row)
    if report["profile"] != case.profile or any(f["blockId"] not in anchors for f in report["findings"]):
        raise ValueError(f"Invalid profile or anchor: {case.name}")
    return {
        "ms": elapsed, "status": report["completeness"], "unchecked": report["unchecked"],
        "model": report["modelVersion"], "rules": report["rulesVersion"],
        "actual": [f"{f['ruleId']}:{f['blockId']}" for f in report["findings"]],
        "suggestions": [[f["problem"], f["recommendation"]] for f in report["findings"]
                        if f["ruleId"] in LANGUAGE],
    }


def marks(values, rule):
    return {value for value in values if value.startswith(rule + ":")}


def score(rows, rule, mode="on"):
    tp = fp = fn = 0
    for row in rows:
        wanted = marks(row["expected"], rule)
        actual = marks(row[mode]["actual"], rule)
        tp += len(wanted & actual)
        fp += len(actual - wanted)
        fn += len(wanted - actual)
    return {
        "TP": tp, "FP": fp, "FN": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
    }


def check_stress():
    path = Path(__file__).resolve().parents[1] / "docs/ml/language-v3.csv"
    rows = []
    with path.open(encoding="utf-8", newline="") as stream:
        for record in csv.DictReader(stream):
            rules = sorted(LANGUAGE)
            expected = record["expected"]
            ids = {hit.rule for hit in detect(record["text"])}
            actual = "".join("1" if rule in ids else "0" for rule in rules)
            if actual != record["actual"] or expected not in {"00", "01", "10", "11"}:
                raise ValueError(f"Regression or invalid label in group {record['group']}")
            rows.append({
                "expected": [f"{rule}:p1" for rule, flag in zip(rules, expected) if flag == "1"],
                "off": {"actual": [f"{rule}:p1" for rule in ids]},
            })
    if len(rows) != 240:
        raise ValueError("Unexpected stress sample size")
    return {rule: score(rows, rule, "off") for rule in sorted(LANGUAGE)}


def validate(data):
    catalog = load_catalog()
    if data["sample"] != VERSION or data["catalog"] != catalog.version:
        raise ValueError("Version mismatch")
    rows = data["rows"]
    for row, case in zip(rows, cases(), strict=True):
        if (row["id"], row["profile"], row["expected"]) != (case.name, case.profile, case.expected.split()):
            raise ValueError("Unexpected sample or labels")
        baseline = row["off"]
        if baseline["model"] or baseline["unchecked"] or baseline["status"] != "complete":
            raise ValueError(f"{case.name}: invalid baseline")
        for mode in ("off", "missing", "on", "agent"):
            result = row[mode]
            if result["ms"] < 0 or result["status"] != ("partial" if result["unchecked"] else "complete"):
                raise ValueError(f"{case.name}: invalid report")
            version = catalog.version if mode == "agent" else f"{catalog.version}+{LOCAL_VERSION}"
            if result["rules"] != version:
                raise ValueError("Unexpected catalog")
            code = [x for x in result["actual"] if x.split(":")[0] in CODE]
            if code != [x for x in baseline["actual"] if x.split(":")[0] in CODE]:
                raise ValueError(f"{case.name}: deterministic findings changed")
            if mode == "missing" and (result["model"] or result["actual"] != baseline["actual"]
                                      or result["unchecked"] != ["Смысловая проверка недоступна."]):
                raise ValueError(f"{case.name}: missing model must degrade explicitly")
        if not data["model"] or any(row[mode]["model"] != data["model"] for mode in ("on", "agent")):
            raise ValueError(f"{case.name}: live model not confirmed")
    if all(row["on"]["unchecked"] for row in rows):
        raise ValueError("No complete live requests")
    for mode in ("off", "missing", "on", "agent"):
        times = [r[mode]["ms"] for r in rows]
        print(mode, "partial", sum(r[mode]["status"] == "partial" for r in rows),
              "total/median/max ms", round(sum(times), 1), median(times), max(times))
        for rule in sorted(CODE | LANGUAGE):
            print(rule, score(rows, rule, mode))


def run(model, port):
    catalog = load_catalog()
    client = OllamaClient(model, port)
    version = client.local_version(5)
    server = client.request("GET", "/api/version", 5)["version"]
    if any(m["name"] == MISSING for m in client.request("GET", "/api/tags", 5)["models"]):
        raise ValueError("Unavailable test tag already exists")
    clients = {
        "off": api_client(catalog),
        "missing": api_client(catalog, OllamaClient(MISSING, port)),
        "on": api_client(catalog, client),
        "agent": api_client(catalog, client, local=False),
    }
    rows = []
    for case in cases():
        row = {"id": case.name, "profile": case.profile, "expected": case.expected.split()}
        for name, api in clients.items():
            row[name] = upload(api, case)
        rows.append(row)
        print(case.name, row["expected"], row["on"]["actual"], row["on"]["status"], row["on"]["ms"])
    return {"sample": VERSION, "catalog": catalog.version, "ollama": server, "model": version, "rows": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--run", type=Path, help="Save a fresh run in a new JSON file")
    action.add_argument("--verify", type=Path, help="Recompute metrics without Ollama")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    if args.run:
        if args.run.exists():
            parser.error("Choose a new output file")
        data = run(args.model, args.port)
        with args.run.open("x", encoding="utf-8") as output:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write("\n")
    else:
        data = json.loads(args.verify.read_text(encoding="utf-8"))
    validate(data)
    print('v3 stress', check_stress())


if __name__ == "__main__":
    main()
