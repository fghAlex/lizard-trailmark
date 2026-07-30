#!/usr/bin/env python3
"""Join one Trailmark batch with one repository-wide Lizard index."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analysis_report_outputs import (  # noqa: E402
    reorder_parameter_count,
    summary_format_path,
    tagged_path,
    without_fields,
    write_summary_csv,
    write_summary_html,
)


DEBUG_ONLY_FIELDS = {
    "trailmark_id",
    "trailmark_ccn",
    "entity_indices",
    "roles",
    "trailmark_ids",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trailmark-json", required=True)
    parser.add_argument("--lizard-index", required=True)
    parser.add_argument("--entities-file", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--summary-output", required=True)
    parser.add_argument("--entities-output", required=True)
    parser.add_argument("--call-graph-output", required=True)
    parser.add_argument("--ccn-threshold", required=True, type=int)
    parser.add_argument("--no-console", action="store_true")
    return parser.parse_args()


FunctionIndex = dict[tuple[str, str], list[dict[str, Any]]]


def build_function_index(functions: list[dict[str, Any]]) -> FunctionIndex:
    index: FunctionIndex = defaultdict(list)
    for function in functions:
        source_file_name = Path(function["source_file_name"]).as_posix()
        name = function["method_name"]
        aliases = {
            name,
            name.replace(" ", ""),
            name.split("::")[-1],
            name.split(".")[-1],
        }
        for alias in aliases:
            index[(source_file_name, alias)].append(function)
    return index


def match_function(unit: dict[str, Any], index: FunctionIndex) -> dict[str, Any] | None:
    location = unit["location"]
    source_file_name = Path(location["source_file_name"]).as_posix()
    candidates = index.get((source_file_name, unit["method_name"]), [])
    if not candidates:
        return None
    expected_line = int(location["start_line"])
    containing = [
        function
        for function in candidates
        if function["start_line"] <= expected_line <= function["end_line"]
    ]
    return min(
        containing or candidates,
        key=lambda function: abs(function["start_line"] - expected_line),
    )


def build_target_report(
    target_item: dict[str, Any], function_index: FunctionIndex
) -> dict[str, Any]:
    base = {
        "entity_index": target_item["entity_index"],
        "language": target_item.get("language"),
        "entity": target_item["entity"],
    }
    if target_item["status"] != "ok":
        return {**base, "status": "error", "error": target_item.get("error")}

    units = [(target_item["target"], "target")]
    units.extend((callee, "callee") for callee in target_item["resolved_callees"])
    reported: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for unit, role in units:
        match = match_function(unit, function_index)
        if match is None:
            missing.append({**unit, "role": role})
            continue
        item = dict(match)
        item.update(
            {
                "role": role,
                "trailmark_id": unit["id"],
                "trailmark_ccn": unit["trailmark_cyclomatic_complexity"],
            }
        )
        reported.append(item)
    reported.sort(
        key=lambda item: (
            0 if item["role"] == "target" else 1,
            -item["ccn"],
            item["method_name"],
            item["source_file_name"],
        )
    )
    target_metrics = next(
        (item for item in reported if item["role"] == "target"), None
    )
    target_name = target_item["target"]["method_name"]
    return {
        **base,
        "status": "ok",
        "target": {"method_name": target_name},
        "summary": {
            "target_reported": target_metrics is not None,
            "trailmark_resolved_callees": len(target_item["resolved_callees"]),
            "trailmark_unresolved": len(target_item["unresolved_callees"]),
            "lizard_reported_total": len(reported),
            "missing_lizard_matches": len(missing),
        },
        "functions": reported,
        "missing_lizard_matches": missing,
        "unresolved_callees": target_item["unresolved_callees"],
    }


def build_enriched_entities(
    document: dict[str, Any], reports: list[dict[str, Any]]
) -> dict[str, Any]:
    entities = document.get("attack_surface_entities")
    if not isinstance(entities, list):
        raise ValueError("attack_surface_entities must be a list")
    reports_by_index = {report["entity_index"]: report for report in reports}
    for index, entity in enumerate(entities):
        if not isinstance(entity, dict):
            continue
        if "parameters" not in entity and "parametrs" in entity:
            entity["parameters"] = entity["parametrs"]
        entity.pop("parametrs", None)
        report = reports_by_index.get(index, {})
        target_function = next(
            (
                function
                for function in report.get("functions", [])
                if function.get("role") == "target"
            ),
            None,
        )
        ccn = target_function.get("ccn") if target_function else None
        entity.pop("ccn", None)
        ordered_entity: dict[str, Any] = {}
        for key, value in entity.items():
            ordered_entity[key] = value
            if key == "parameters":
                ordered_entity["ccn"] = ccn
        if "ccn" not in ordered_entity:
            ordered_entity["ccn"] = ccn
        entity.clear()
        entity.update(ordered_entity)
    return document


def print_target(report: dict[str, Any]) -> None:
    index = report["entity_index"] + 1
    if report["status"] != "ok":
        print(f"\n[{index}] ERROR: {report['error']}")
        return
    target = report["target"]
    print(f"\n[{index}] {target['method_name']} and its callees")
    summary = report["summary"]
    print(
        f"Target reported: {summary['target_reported']}; "
        f"resolved: {summary['trailmark_resolved_callees']}; "
        f"unresolved: {summary['trailmark_unresolved']}"
    )
    header = f"{'FUNCTION':34} {'CCN':>5} {'NLOC':>6} {'TOKENS':>7} {'PARAM':>6} {'ND':>4}  LOCATION"
    print(header)
    print("-" * len(header))
    for function in report["functions"]:
        method_name = (
            f"* {function['method_name']}"
            if function["role"] == "target"
            else function["method_name"]
        )
        print(
            f"{method_name[:34]:34} {function['ccn']:5d} {function['nloc']:6d} "
            f"{function['token_count']:7d} {function['parameter_count']:6d} "
            f"{function['max_nesting_depth']:4d}  "
            f"{function['source_file_name']}:{function['start_line']}"
        )


def build_ccn_summary(
    reports: list[dict[str, Any]], threshold: int, repository_path: str
) -> dict[str, Any]:
    """Deduplicate high-CCN functions across every entity result."""
    aggregated: dict[tuple[str, int, str], dict[str, Any]] = {}
    for report in reports:
        if report["status"] != "ok":
            continue
        entity_index = report["entity_index"]
        for function in report["functions"]:
            if function["ccn"] <= threshold:
                continue
            key = (
                function["source_file_name"],
                function["start_line"],
                function["method_name"],
            )
            if key not in aggregated:
                item = {
                    field: value
                    for field, value in function.items()
                    if field not in {"role", "trailmark_id"}
                }
                item["entity_indices"] = []
                item["roles"] = []
                item["trailmark_ids"] = []
                aggregated[key] = item
            item = aggregated[key]
            if entity_index not in item["entity_indices"]:
                item["entity_indices"].append(entity_index)
            if function["role"] not in item["roles"]:
                item["roles"].append(function["role"])
            trailmark_id = function.get("trailmark_id")
            if trailmark_id and trailmark_id not in item["trailmark_ids"]:
                item["trailmark_ids"].append(trailmark_id)
    functions = sorted(
        aggregated.values(),
        key=lambda item: (
            -item["ccn"],
            item["method_name"],
            item["source_file_name"],
            item["start_line"],
        ),
    )
    return {
        "report": "high CCN functions across all entities",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "repository_path": repository_path,
        "filter": {"metric": "ccn", "operator": ">", "threshold": threshold},
        "summary": {
            "entities_total": len(reports),
            "unique_functions_above_threshold": len(functions),
        },
        "functions": functions,
    }


def main() -> int:
    args = parse_args()
    trailmark = json.loads(Path(args.trailmark_json).read_text())
    lizard = json.loads(Path(args.lizard_index).read_text())
    function_index = build_function_index(lizard["functions"])
    reports = [build_target_report(item, function_index) for item in trailmark["targets"]]
    succeeded = sum(item["status"] == "ok" for item in reports)
    combined = {
        "report": "combined function and callees complexity",
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "entities_file": str(Path(args.entities_file).resolve()),
        "repository_path": trailmark["source"],
        "scope": trailmark["scope"],
        "tools": {
            "trailmark": {
                "runs": trailmark.get("runs", 1),
                "languages": trailmark.get("languages", [trailmark.get("language")]),
            },
            "lizard": {
                "runs": 1,
                "version": lizard["version"],
                "files_analyzed": lizard["files_analyzed"],
                "functions_analyzed": lizard["functions_analyzed"],
            },
        },
        "summary": {
            "entities_total": len(reports),
            "entities_succeeded": succeeded,
            "entities_failed": len(reports) - succeeded,
        },
        "targets": reports,
    }
    try:
        import yaml
    except ImportError:
        print("error: PyYAML is required", file=sys.stderr)
        return 2
    combined = reorder_parameter_count(combined)
    output = Path(args.output).resolve()
    debug_output = tagged_path(output, "debug")
    output.parent.mkdir(parents=True, exist_ok=True)
    debug_output.write_text(
        yaml.safe_dump(combined, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    public_combined = without_fields(combined, DEBUG_ONLY_FIELDS)
    output.write_text(
        yaml.safe_dump(public_combined, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    ccn_summary = build_ccn_summary(reports, args.ccn_threshold, trailmark["source"])
    ccn_summary = reorder_parameter_count(ccn_summary)
    summary_output = Path(args.summary_output).resolve()
    summary_debug_output = tagged_path(summary_output, "debug")
    summary_csv_output = summary_format_path(summary_output, ".csv")
    summary_html_output = summary_format_path(summary_output, ".html")
    summary_output.parent.mkdir(parents=True, exist_ok=True)
    summary_debug_output.write_text(
        yaml.safe_dump(ccn_summary, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    public_ccn_summary = without_fields(ccn_summary, DEBUG_ONLY_FIELDS)
    summary_output.write_text(
        yaml.safe_dump(public_ccn_summary, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    write_summary_csv(public_ccn_summary, summary_csv_output)
    report_language = next(
        (
            str(report["language"])
            for report in reports
            if report.get("language")
        ),
        "",
    )
    write_summary_html(
        public_ccn_summary,
        summary_html_output,
        "Trailmark + Lizard analysis",
        report_language,
    )
    entities_document = yaml.safe_load(Path(args.entities_file).read_text())
    if not isinstance(entities_document, dict):
        print("error: entities YAML root must be a mapping", file=sys.stderr)
        return 2
    try:
        enriched_entities = build_enriched_entities(entities_document, reports)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    entities_output = Path(args.entities_output).resolve()
    entities_output.parent.mkdir(parents=True, exist_ok=True)
    entities_output.write_text(
        yaml.safe_dump(enriched_entities, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    call_graph = [
        item["call_tree"]
        for item in trailmark["targets"]
        if item.get("status") == "ok" and isinstance(item.get("call_tree"), dict)
    ]
    call_graph_output = Path(args.call_graph_output).resolve()
    call_graph_output.parent.mkdir(parents=True, exist_ok=True)
    call_graph_output.write_text(
        json.dumps(call_graph, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if not args.no_console:
        print(
            f"Lizard project index: {lizard['files_analyzed']} files, "
            f"{lizard['functions_analyzed']} functions"
        )
        for report in reports:
            print_target(report)
    print(f"Combined: {succeeded}/{len(reports)} targets succeeded", file=sys.stderr)
    print(f"YAML: {output}", file=sys.stderr)
    print(
        f"CCN > {args.ccn_threshold}: "
        f"{ccn_summary['summary']['unique_functions_above_threshold']} unique functions",
        file=sys.stderr,
    )
    print(f"Summary YAML: {summary_output}", file=sys.stderr)
    print(f"Debug YAML: {debug_output}", file=sys.stderr)
    print(f"Summary debug YAML: {summary_debug_output}", file=sys.stderr)
    print(f"Summary CSV: {summary_csv_output}", file=sys.stderr)
    print(f"Summary HTML: {summary_html_output}", file=sys.stderr)
    print(f"Entities YAML: {entities_output}", file=sys.stderr)
    print(f"Call graph JSON: {call_graph_output}", file=sys.stderr)
    return 0 if succeeded == len(reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
