#!/usr/bin/env python3
"""Build one Trailmark graph and query every configured target."""

from __future__ import annotations

import argparse
from difflib import SequenceMatcher
import json
import os
import re
import sys
from pathlib import Path
from typing import Any


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--entities-json", required=True)
    parser.add_argument("--language", required=True)
    parser.add_argument("--scope", choices=("direct", "transitive"), default="direct")
    parser.add_argument("--output", required=True, help="combined Trailmark JSON")
    parser.add_argument("--output-dir", required=True, help="per-target JSON directory")
    parser.add_argument("--grammar-site-packages")
    return parser.parse_args()


def repository_relative_path(path: str, source: Path) -> str:
    return Path(os.path.relpath(Path(path).resolve(), source)).as_posix()


def unit_dict(unit: Any, source: Path) -> dict[str, Any]:
    location = unit.location
    return {
        "id": unit.id,
        "method_name": unit.name,
        "parameters": " , ".join(parameter.name for parameter in unit.parameters),
        "kind": unit.kind.value,
        "origin": unit.origin.value,
        "location": {
            "source_file_name": repository_relative_path(location.file_path, source),
            "start_line": location.start_line,
            "end_line": location.end_line,
        },
        "trailmark_cyclomatic_complexity": unit.cyclomatic_complexity,
    }


def safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in "_.-" else "-" for char in value)


def path_similarity(target: str, candidate: str) -> tuple[int, float, int, int]:
    """Rank paths primarily by their matching trailing components."""
    target_parts = [
        part.casefold() for part in target.replace("\\", "/").split("/") if part
    ]
    candidate_parts = [
        part.casefold() for part in candidate.replace("\\", "/").split("/") if part
    ]
    common_suffix = 0
    for target_part, candidate_part in zip(
        reversed(target_parts), reversed(candidate_parts)
    ):
        if target_part != candidate_part:
            break
        common_suffix += 1
    similarity = SequenceMatcher(
        None,
        "/".join(target_parts),
        "/".join(candidate_parts),
    ).ratio()
    return (
        common_suffix,
        similarity,
        -abs(len(target_parts) - len(candidate_parts)),
        -len(candidate_parts),
    )


def match_source_file(
    candidates: list[Any],
    source_file: str,
    source: Path,
    function: str,
) -> list[Any]:
    """Prefer an exact file, then the candidate with the closest path suffix."""
    expected_file = (source / source_file).resolve()
    exact = [
        unit
        for unit in candidates
        if Path(unit.location.file_path).resolve() == expected_file
    ]
    if exact:
        return exact

    candidates_by_path: dict[str, list[Any]] = {}
    for unit in candidates:
        relative_path = repository_relative_path(unit.location.file_path, source)
        candidates_by_path.setdefault(relative_path, []).append(unit)
    ranked = sorted(candidates_by_path)
    if not ranked:
        return []
    chosen_path = max(
        ranked,
        key=lambda candidate_path: path_similarity(source_file, candidate_path),
    )
    score = path_similarity(source_file, chosen_path)
    if score[0] == 0:
        return []
    print(
        f"[ALERT] Trailmark path fallback for {function}: "
        f"{source_file} -> {chosen_path}",
        file=sys.stderr,
    )
    return candidates_by_path[chosen_path]


def call_tree(
    call_index: dict[str, list[Any]],
    unit: Any,
    ancestors: frozenset[str],
    expanded: set[str],
) -> dict[str, Any]:
    """Represent caller/callee edges as a finite nested JSON tree."""
    calls: list[dict[str, Any]] = []
    for callee in call_index.get(unit.id, []):
        if callee.id not in ancestors and callee.id not in expanded:
            expanded.add(callee.id)
            calls.append(
                call_tree(
                    call_index,
                    callee,
                    ancestors | frozenset({callee.id}),
                    expanded,
                )
            )
        else:
            # Retain repeated call sites and recursive edges, but expand each
            # reachable method once so a shared graph does not grow
            # combinatorially when serialized as a tree.
            calls.append({"method_name": callee.name, "calls": []})
    return {"method_name": unit.name, "calls": calls}


def configure_offline_grammar(language: str, site_packages: Path) -> None:
    """Prefer an installed tree-sitter grammar over a lazy network download."""
    if not site_packages.is_dir():
        return
    from importlib import import_module

    from tree_sitter import Language

    sys.path.append(str(site_packages.resolve()))
    grammar_specs = {
        "c": ("tree_sitter_c", "language"),
        "cpp": ("tree_sitter_cpp", "language"),
        "python": ("tree_sitter_python", "language"),
        "javascript": ("tree_sitter_javascript", "language"),
        "typescript": ("tree_sitter_typescript", "language_typescript"),
        "java": ("tree_sitter_java", "language"),
        "go": ("tree_sitter_go", "language"),
        "ruby": ("tree_sitter_ruby", "language"),
        "objc": ("tree_sitter_objc", "language"),
    }
    module_name, factory_name = grammar_specs[language]
    try:
        grammar_module = import_module(module_name)
    except ImportError:
        return
    grammar = Language(getattr(grammar_module, factory_name)())
    parser_module = import_module(f"trailmark.parsers.{language}.parser")
    if language == "cpp" and ".h" not in parser_module._EXTENSIONS:
        parser_module._EXTENSIONS = (*parser_module._EXTENSIONS, ".h")
    if language == "c":
        parser_module._get_language = lambda _name: grammar
    else:
        parser_module.get_language = lambda _name: grammar


def query_target(
    engine: Any,
    graph: Any,
    source: Path,
    entity: dict[str, Any],
    index: int,
    language: str,
    scope: str,
    call_index: dict[str, list[Any]],
) -> dict[str, Any]:
    function = str(entity["method_name"])
    candidates = [
        unit
        for unit in graph.nodes.values()
        if unit.name == function and unit.origin.value == "source"
    ]
    source_file = entity.get("source_file_name")
    container = entity.get("container_name") or entity.get("class_name")
    receiver = entity.get("receiver_type") if language == "go" else None
    container = receiver or container
    if container:
        expected_suffix = f":{container}.{function}"
        candidates = [unit for unit in candidates if unit.id.endswith(expected_suffix)]

    if language == "go" and entity.get("pkg"):
        pkg = str(entity["pkg"]).rstrip("/").rsplit("/", 1)[-1]
        package_re = re.compile(rf"^\s*package\s+{re.escape(pkg)}\b", re.MULTILINE)
        candidates = [
            unit
            for unit in candidates
            if package_re.search(Path(unit.location.file_path).read_text(errors="replace"))
        ]

    coordinates = entity.get("source_coordinates")
    valid_coordinates: list[tuple[int | None, int | None]] = []
    if isinstance(coordinates, list):
        for coordinate in coordinates:
            if not isinstance(coordinate, dict):
                continue
            raw_start = str(coordinate.get("start", "")).strip()
            raw_end = str(coordinate.get("end", "")).strip()
            start_line = int(raw_start) if raw_start.isdigit() else None
            end_line = int(raw_end) if raw_end.isdigit() else None
            if start_line is not None or end_line is not None:
                valid_coordinates.append((start_line, end_line))
    if valid_coordinates:
        candidates = [
            unit
            for unit in candidates
            if any(
                (start is None or unit.location.start_line <= start <= unit.location.end_line)
                and (end is None or unit.location.start_line <= end <= unit.location.end_line)
                for start, end in valid_coordinates
            )
        ]

    parameters = str(entity.get("parameters", entity.get("parametrs", ""))).strip()
    if parameters:
        expected_count = len([item for item in parameters.split(",") if item.strip()])
        candidates = [unit for unit in candidates if len(unit.parameters) == expected_count]
    if source_file:
        candidates = match_source_file(
            candidates,
            str(source_file),
            source,
            function,
        )
    public_entity = {key: value for key, value in entity.items() if not key.startswith("_")}
    base = {"entity_index": index, "language": language, "entity": public_entity}
    if not candidates:
        return {**base, "status": "error", "error": f"function not found: {function}"}
    if len(candidates) > 1:
        locations = [
            f"{repository_relative_path(u.location.file_path, source)}:{u.location.start_line}"
            for u in candidates
        ]
        return {
            **base,
            "status": "error",
            "error": f"ambiguous function: {function}",
            "candidate_locations": locations,
        }

    target = candidates[0]
    if scope == "direct":
        raw_units = engine._store.callees_of(target.id)
    else:
        ids = engine._store.reachable_from(target.id)
        raw_units = [graph.nodes[node_id] for node_id in ids if node_id in graph.nodes]
    callees = sorted(
        {unit.id: unit for unit in raw_units}.values(),
        key=lambda unit: (unit.name, unit.id),
    )
    resolved = [
        unit_dict(unit, source) for unit in callees if unit.origin.value == "source"
    ]
    unresolved = [
        unit_dict(unit, source) for unit in callees if unit.origin.value != "source"
    ]
    return {
        **base,
        "status": "ok",
        "target": unit_dict(target, source),
        "resolved_callees": resolved,
        "unresolved_callees": unresolved,
        # The YAML scope controls which functions receive Lizard metrics. The
        # separate call-graph export is always the full reachable hierarchy.
        "call_tree": call_tree(
            call_index,
            target,
            frozenset({target.id}),
            {target.id},
        ),
    }


def main() -> int:
    args = parse_args()
    source = Path(args.source).resolve()
    entities_path = Path(args.entities_json).resolve()
    output = Path(args.output).resolve()
    output_dir = Path(args.output_dir).resolve()
    if not source.is_dir() or not entities_path.is_file():
        print("error: source directory or entities JSON does not exist", file=sys.stderr)
        return 2
    entities = json.loads(entities_path.read_text())
    if not isinstance(entities, list):
        print("error: entities JSON must contain a list", file=sys.stderr)
        return 2

    try:
        from trailmark.query.api import QueryEngine
    except ImportError as exc:
        print(f"error: Trailmark is unavailable: {exc}", file=sys.stderr)
        return 2

    if args.grammar_site_packages:
        configure_offline_grammar(args.language, Path(args.grammar_site_packages))

    print(
        f"Trailmark[{args.language}]: parsing {source} once for {len(entities)} targets",
        file=sys.stderr,
    )
    engine = QueryEngine.from_directory(
        str(source), language=args.language, detect_entrypoints_=False
    )
    graph = engine._store._graph
    call_index: dict[str, list[Any]] = {}
    for edge in graph.edges:
        if edge.kind.value != "calls":
            continue
        callee = graph.nodes.get(edge.target_id)
        if callee is not None:
            call_index.setdefault(edge.source_id, []).append(callee)
    results = [
        query_target(
            engine,
            graph,
            source,
            entity,
            int(entity.get("_entity_index", index)),
            args.language,
            args.scope,
            call_index,
        )
        for index, entity in enumerate(entities)
    ]
    payload = {
        "tool": "trailmark",
        "source": str(source),
        "language": args.language,
        "scope": args.scope,
        "targets": results,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    output_dir.mkdir(parents=True, exist_ok=True)
    for stale_report in output_dir.glob("*.json"):
        stale_report.unlink()
    for item in results:
        name = safe_name(str(item["entity"]["method_name"])) or "function"
        target_path = output_dir / f"{item['entity_index']:03d}-{name}.json"
        target_payload = {
            "tool": "trailmark",
            "source": str(source),
            "language": args.language,
            "scope": args.scope,
            **item,
        }
        target_path.write_text(
            json.dumps(target_payload, indent=2, ensure_ascii=False) + "\n"
        )
        item["trailmark_report"] = str(target_path)
    # Rewrite combined output with paths to the per-target reports.
    output.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
    succeeded = sum(item["status"] == "ok" for item in results)
    print(f"Trailmark: {succeeded}/{len(results)} targets resolved", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
