#!/usr/bin/env python3
"""Analyze all configured-language files once and persist Lizard metrics."""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import sys
from pathlib import Path
from typing import Any

from language_support import LANGUAGE_EXTENSIONS, extensions_for


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--lizard-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--languages", required=True, help="comma-separated normalized languages")
    return parser.parse_args()


def metrics(function: Any) -> dict[str, Any]:
    return {
        "name": function.name,
        "long_name": function.long_name,
        "file": str(Path(function.filename).resolve()),
        "start_line": function.start_line,
        "end_line": function.end_line,
        "length": function.length,
        "nloc": function.nloc,
        "ccn": function.cyclomatic_complexity,
        "token_count": function.token_count,
        "parameter_count": function.parameter_count,
        "parameters": function.parameters,
        "max_nesting_depth": function.max_nesting_depth,
        "fan_in": function.fan_in,
        "fan_out": function.fan_out,
        "general_fan_out": function.general_fan_out,
        "language": function.analysis_language,
    }


def calculate_project_fan_metrics(file_infos: list[Any]) -> None:
    """Calculate IO-extension metrics once, without its quadratic file loop.

    The bundled IO extension repeatedly revisits all prior functions after
    every file. Lizard's IO tokenizer is still used; only aggregation is
    replaced by a two-pass project-wide calculation.
    """
    functions = [function for info in file_infos for function in info.function_list]
    names_by_file: dict[str, set[str]] = defaultdict(set)
    functions_by_name: dict[tuple[str, str], list[Any]] = defaultdict(list)
    for function in functions:
        names_by_file[str(Path(function.filename).resolve())].add(function.unqualified_name)
        functions_by_name[(function.analysis_language, function.unqualified_name)].append(function)

    structures = {
        "if", "else", "elif", "for", "foreach", "while", "do", "try",
        "catch", "switch", "finally", "except", "with",
    }
    punctuations = {"(", ")", "{", "}"}
    for function in functions:
        tokens = getattr(function, "tokens", [])
        counts = Counter(tokens)
        local_names = names_by_file[str(Path(function.filename).resolve())]
        function.fan_out = sum(counts[name] for name in local_names)
        bracket_indices = [index for index, token in enumerate(tokens) if token == "("]
        function.general_fan_out = sum(
            1
            for index in bracket_indices[1:]
            if index > 0 and tokens[index - 1] not in structures | punctuations
        )
        for called_name, count in counts.items():
            definitions = functions_by_name.get((function.analysis_language, called_name), [])
            # A bare name cannot reliably distinguish multiple static/global
            # definitions. Count only unambiguous project-wide matches.
            if len(definitions) == 1:
                definitions[0].fan_in += count


def main() -> int:
    args = parse_args()
    source = Path(args.source).resolve()
    lizard_dir = Path(args.lizard_dir).resolve()
    output = Path(args.output).resolve()
    languages = {item.strip() for item in args.languages.split(",") if item.strip()}
    unknown = languages - set(LANGUAGE_EXTENSIONS)
    if not languages or unknown:
        print(f"error: unsupported Lizard languages: {sorted(unknown)}", file=sys.stderr)
        return 2
    if not source.is_dir() or not (lizard_dir / "lizard.py").is_file():
        print("error: source or Lizard directory does not exist", file=sys.stderr)
        return 2
    sys.path.insert(0, str(lizard_dir))
    import lizard  # type: ignore[import-not-found]
    from lizard_ext import version as lizard_version  # type: ignore[import-not-found]

    allowed_extensions = extensions_for(languages)
    files = sorted(
        str(path.resolve())
        for path in source.rglob("*")
        if path.is_file()
        and path.suffix.lower() in allowed_extensions
        and ".git" not in path.parts
    )
    print(f"Lizard: analyzing the complete repository ({len(files)} files)", file=sys.stderr)
    extensions = lizard.get_extensions(["ND", "IO"])
    analyzer = lizard.FileAnalyzer(extensions)
    # Do not call analyze_files(): its IO cross_file_process revisits every
    # previously parsed function for every new file (quadratic on large repos).
    file_infos = [analyzer(filename) for filename in files]
    extension_language = {
        extension: language
        for language in sorted(languages)
        for extension in LANGUAGE_EXTENSIONS[language]
    }
    for info in file_infos:
        language = extension_language[Path(info.filename).suffix.lower()]
        for function in info.function_list:
            function.analysis_language = language
    calculate_project_fan_metrics(file_infos)
    functions = [metrics(function) for info in file_infos for function in info.function_list]
    functions.sort(key=lambda item: (item["file"], item["start_line"], item["name"]))
    payload = {
        "tool": "lizard",
        "version": lizard_version,
        "source": str(source),
        "languages": sorted(languages),
        "files_analyzed": len(files),
        "functions_analyzed": len(functions),
        "fan_metrics": "project-wide two-pass aggregation of Lizard IO tokens",
        "functions": functions,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False) + "\n")
    print(f"Lizard: indexed {len(functions)} functions -> {output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
