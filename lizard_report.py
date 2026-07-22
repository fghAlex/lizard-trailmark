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


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trailmark-json", required=True)
    parser.add_argument("--lizard-index", required=True)
    parser.add_argument("--entities-file", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--summary-output", required=True)
    parser.add_argument("--ccn-threshold", required=True, type=int)
    parser.add_argument("--no-console", action="store_true")
    return parser.parse_args()


FunctionIndex = dict[tuple[str, str], list[dict[str, Any]]]


def build_function_index(functions: list[dict[str, Any]]) -> FunctionIndex:
    index: FunctionIndex = defaultdict(list)
    for function in functions:
        file_path = str(Path(function["file"]).resolve())
        name = function["name"]
        aliases = {
            name,
            name.replace(" ", ""),
            name.split("::")[-1],
            name.split(".")[-1],
        }
        for alias in aliases:
            index[(file_path, alias)].append(function)
    return index


def match_function(unit: dict[str, Any], index: FunctionIndex) -> dict[str, Any] | None:
    location = unit["location"]
    expected_file = Path(location["file_path"]).resolve()
    candidates = index.get((str(expected_file), unit["name"]), [])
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
            item["name"],
            item["file"],
        )
    )
    target_metrics = next(
        (item for item in reported if item["role"] == "target"),
        {
            "name": target_item["target"]["name"],
            "role": "target",
            "lizard_match": False,
            "location": target_item["target"]["location"],
        },
    )
    return {
        **base,
        "status": "ok",
        "target": target_metrics,
        "summary": {
            "target_reported": target_metrics.get("lizard_match") is not False,
            "trailmark_resolved_callees": len(target_item["resolved_callees"]),
            "trailmark_unresolved": len(target_item["unresolved_callees"]),
            "lizard_reported_total": len(reported),
            "missing_lizard_matches": len(missing),
        },
        "functions": reported,
        "missing_lizard_matches": missing,
        "unresolved_callees": target_item["unresolved_callees"],
    }


def print_target(report: dict[str, Any]) -> None:
    index = report["entity_index"] + 1
    if report["status"] != "ok":
        print(f"\n[{index}] ERROR: {report['error']}")
        return
    target = report["target"]
    print(f"\n[{index}] {target['name']} and its callees")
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
        name = f"* {function['name']}" if function["role"] == "target" else function["name"]
        print(
            f"{name[:34]:34} {function['ccn']:5d} {function['nloc']:6d} "
            f"{function['token_count']:7d} {function['parameter_count']:6d} "
            f"{function['max_nesting_depth']:4d}  {function['file']}:{function['start_line']}"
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
            key = (function["file"], function["start_line"], function["name"])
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
        key=lambda item: (-item["ccn"], item["name"], item["file"], item["start_line"]),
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
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        yaml.safe_dump(combined, allow_unicode=True, sort_keys=False), encoding="utf-8"
    )
    ccn_summary = build_ccn_summary(reports, args.ccn_threshold, trailmark["source"])
    summary_output = Path(args.summary_output).resolve()
    summary_output.parent.mkdir(parents=True, exist_ok=True)
    summary_output.write_text(
        yaml.safe_dump(ccn_summary, allow_unicode=True, sort_keys=False), encoding="utf-8"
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
    return 0 if succeeded == len(reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
