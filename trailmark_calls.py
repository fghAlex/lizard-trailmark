#!/usr/bin/env python3
"""Build one Trailmark graph and query every configured target."""

from __future__ import annotations

import argparse
import json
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


def unit_dict(unit: Any) -> dict[str, Any]:
    location = unit.location
    return {
        "id": unit.id,
        "name": unit.name,
        "kind": unit.kind.value,
        "origin": unit.origin.value,
        "location": {
            "file_path": location.file_path,
            "start_line": location.start_line,
            "end_line": location.end_line,
        },
        "trailmark_cyclomatic_complexity": unit.cyclomatic_complexity,
        "parameters": [parameter.name for parameter in unit.parameters],
    }


def safe_name(value: str) -> str:
    return "".join(char if char.isalnum() or char in "_.-" else "-" for char in value)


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
) -> dict[str, Any]:
    function = str(entity["method_name"])
    candidates = [
        unit
        for unit in graph.nodes.values()
        if unit.name == function and unit.origin.value == "source"
    ]
    source_file = entity.get("source_file_name")
    if source_file:
        expected_file = (source / str(source_file)).resolve()
        candidates = [
            unit
            for unit in candidates
            if Path(unit.location.file_path).resolve() == expected_file
        ]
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

    parameters = str(entity.get("parametrs", "")).strip()
    if parameters:
        expected_count = len([item for item in parameters.split(",") if item.strip()])
        candidates = [unit for unit in candidates if len(unit.parameters) == expected_count]
    public_entity = {key: value for key, value in entity.items() if not key.startswith("_")}
    base = {"entity_index": index, "language": language, "entity": public_entity}
    if not candidates:
        return {**base, "status": "error", "error": f"function not found: {function}"}
    if len(candidates) > 1:
        locations = [f"{u.location.file_path}:{u.location.start_line}" for u in candidates]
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
    resolved = [unit_dict(unit) for unit in callees if unit.origin.value == "source"]
    unresolved = [unit_dict(unit) for unit in callees if unit.origin.value != "source"]
    return {
        **base,
        "status": "ok",
        "target": unit_dict(target),
        "resolved_callees": resolved,
        "unresolved_callees": unresolved,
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
    results = [
        query_target(
            engine,
            graph,
            source,
            entity,
            int(entity.get("_entity_index", index)),
            args.language,
            args.scope,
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
