#!/usr/bin/env python3
"""Orchestrate one full Lizard run and one batch Trailmark run."""

from __future__ import annotations

import argparse
from collections import defaultdict
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from language_support import normalize_language


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True)
    return parser.parse_args()


def load_yaml(path: Path) -> dict[str, Any]:
    try:
        import yaml
    except ImportError:
        print("error: PyYAML is required", file=sys.stderr)
        raise SystemExit(2)
    try:
        value = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as exc:
        print(f"error: cannot read YAML {path}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if not isinstance(value, dict):
        print(f"error: YAML root must be a mapping: {path}", file=sys.stderr)
        raise SystemExit(2)
    return value


def path_from(base: Path, value: str | Path) -> Path:
    path = Path(value).expanduser()
    return (base / path).absolute() if not path.is_absolute() else path.absolute()


def find_offline_grammar(repo: Path) -> Path:
    lib = repo / ".trailmark-test" / ".venv" / "lib"
    for candidate in sorted(lib.glob("python*/site-packages")):
        if (candidate / "tree_sitter_c").exists():
            return candidate.absolute()
    return (lib / "python3.12" / "site-packages").absolute()


def entities_from(document: dict[str, Any]) -> list[dict[str, Any]]:
    entities = document.get("attack_surface_entities")
    if not isinstance(entities, list) or not entities:
        raise ValueError("attack_surface_entities must be a non-empty list")
    normalized: list[dict[str, Any]] = []
    for index, entity in enumerate(entities):
        if not isinstance(entity, dict) or not entity.get("method_name"):
            raise ValueError(f"attack_surface_entities[{index}] has no method_name")
        language = normalize_language(entity.get("language"), entity.get("source_file_name"))
        if language == "go" and (not entity.get("pkg") or not entity.get("receiver_type")):
            raise ValueError(
                f"attack_surface_entities[{index}] for Go requires pkg and receiver_type"
            )
        item = dict(entity)
        if "parameters" not in item and "parametrs" in item:
            item["parameters"] = item["parametrs"]
        item.pop("parametrs", None)
        item["_entity_index"] = index
        item["_normalized_language"] = language
        normalized.append(item)
    return normalized


def run(command: list[str], *, env: dict[str, str] | None = None) -> int:
    try:
        subprocess.run(command, check=True, env=env)
    except subprocess.CalledProcessError as exc:
        return exc.returncode
    return 0


def main() -> int:
    args = parse_args()
    script_dir = Path(__file__).absolute().parent
    repo_dir = script_dir.parent
    config_path = Path(args.config).absolute()
    if not config_path.is_file():
        print(f"error: configuration file not found: {config_path}", file=sys.stderr)
        return 2
    config = load_yaml(config_path)
    base = config_path.parent
    analysis = config.get("analysis", {})
    tools = config.get("tools", {})
    if not isinstance(analysis, dict) or not isinstance(tools, dict):
        print("error: analysis and tools must be mappings", file=sys.stderr)
        return 2
    if not config.get("entities_file") or not config.get("repository_path"):
        print("error: config must set entities_file and repository_path", file=sys.stderr)
        return 2

    entities_path = path_from(base, str(config["entities_file"]))
    entities_document = load_yaml(entities_path)
    try:
        entities = entities_from(entities_document)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    source = path_from(base, str(config["repository_path"]))
    scope = str(analysis.get("scope", "direct"))
    if scope not in {"direct", "transitive"}:
        print("error: analysis.scope must be direct or transitive", file=sys.stderr)
        return 2
    console = analysis.get("console", True)
    if not isinstance(console, bool):
        print("error: analysis.console must be true or false", file=sys.stderr)
        return 2

    output = path_from(base, str(analysis.get("output", "results/report.yaml")))
    summary_output = path_from(
        base, str(analysis.get("summary_output", "results/summary-report.yaml"))
    )
    entities_output = path_from(
        base, str(analysis.get("entities_output", output.parent / entities_path.name))
    )
    call_graph_output = path_from(
        base, str(analysis.get("call_graph_output", output.parent / "call-graph.json"))
    )
    work_dir = path_from(base, str(analysis.get("work_dir", "work")))
    ccn_threshold = analysis.get("ccn_threshold", 10)
    if not isinstance(ccn_threshold, int) or isinstance(ccn_threshold, bool):
        print("error: analysis.ccn_threshold must be an integer", file=sys.stderr)
        return 2
    lizard_dir = path_from(base, tools.get("lizard_dir", repo_dir / "LIZARD"))
    trailmark_python = path_from(
        base,
        tools.get(
            "trailmark_python",
            repo_dir / ".trailmark-test" / "trailmark" / ".venv" / "bin" / "python",
        ),
    )
    trailmark_src = path_from(
        base,
        tools.get("trailmark_src", repo_dir / ".trailmark-test" / "trailmark" / "src"),
    )
    grammar_path = path_from(
        base,
        tools.get(
            "grammar_site_packages",
            tools.get("tree_sitter_c_path", find_offline_grammar(repo_dir)),
        ),
    )

    # Keep all intermediate artifacts visible under the configured project-local
    # work directory. A subsequent run overwrites files with the same names.
    work_dir.mkdir(parents=True, exist_ok=True)
    lizard_index = work_dir / "lizard-index.json"
    trailmark_batch = work_dir / "trailmark-report.json"
    trailmark_dir = work_dir / "trailmark-reports"
    entities_json = work_dir / "entities.json"
    entities_json.write_text(json.dumps(entities, ensure_ascii=False, indent=2), encoding="utf-8")

    # Lizard intentionally runs first and sees the complete repository so one
    # project-wide metric index can be reused for every configured target.
    lizard_status = run(
        [
            sys.executable,
            str(script_dir / "lizard_index.py"),
            "--source",
            str(source),
            "--lizard-dir",
            str(lizard_dir),
            "--output",
            str(lizard_index),
            "--languages",
            ",".join(sorted({item["_normalized_language"] for item in entities})),
        ]
    )
    if lizard_status:
        return lizard_status

    env = os.environ.copy()
    env["PYTHONPATH"] = str(trailmark_src) + (
        os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else ""
    )
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entity in entities:
        groups[entity["_normalized_language"]].append(entity)
    all_targets: list[dict[str, Any]] = []
    for language, language_entities in sorted(groups.items()):
        language_entities_json = work_dir / f"entities-{language}.json"
        language_entities_json.write_text(
            json.dumps(language_entities, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        language_report = work_dir / f"trailmark-report-{language}.json"
        trailmark_status = run(
            [
                str(trailmark_python),
                str(script_dir / "trailmark_calls.py"),
                "--source",
                str(source),
                "--entities-json",
                str(language_entities_json),
                "--language",
                language,
                "--scope",
                scope,
                "--grammar-site-packages",
                str(grammar_path),
                "--output",
                str(language_report),
                "--output-dir",
                str(trailmark_dir / language),
            ],
            env=env,
        )
        if trailmark_status:
            return trailmark_status
        language_payload = json.loads(language_report.read_text())
        all_targets.extend(language_payload["targets"])
    all_targets.sort(key=lambda item: item["entity_index"])
    trailmark_batch.write_text(
        json.dumps(
            {
                "tool": "trailmark",
                "source": str(source),
                "languages": sorted(groups),
                "runs": len(groups),
                "scope": scope,
                "targets": all_targets,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    report_command = [
        sys.executable,
        str(script_dir / "lizard_report.py"),
        "--trailmark-json",
        str(trailmark_batch),
        "--lizard-index",
        str(lizard_index),
        "--entities-file",
        str(entities_path),
        "--output",
        str(output),
        "--summary-output",
        str(summary_output),
        "--entities-output",
        str(entities_output),
        "--call-graph-output",
        str(call_graph_output),
        "--ccn-threshold",
        str(ccn_threshold),
    ]
    if not console:
        report_command.append("--no-console")
    return run(report_command)


if __name__ == "__main__":
    raise SystemExit(main())
