#!/usr/bin/env python3
"""Analyze all configured-language files once and persist Lizard metrics."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from language_support import LANGUAGE_EXTENSIONS, extensions_for


def signature_parameters(function: Any) -> str:
    """Return the typed parameter list from Lizard's one-line signature."""
    long_name = " ".join(str(function.long_name).split())
    opening = long_name.find("(")
    closing = long_name.rfind(")")
    if opening >= 0 and closing > opening:
        return long_name[opening + 1 : closing].strip()
    return " , ".join(str(parameter).strip() for parameter in function.parameters)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True)
    parser.add_argument("--lizard-dir", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--languages", required=True, help="comma-separated normalized languages")
    return parser.parse_args()


def metrics(function: Any, source: Path) -> dict[str, Any]:
    return {
        "method_name": function.name,
        "parameters": signature_parameters(function),
        "source_file_name": Path(function.filename).resolve().relative_to(source).as_posix(),
        "parameter_count": function.parameter_count,
        "start_line": function.start_line,
        "end_line": function.end_line,
        "length": function.length,
        "nloc": function.nloc,
        "ccn": function.cyclomatic_complexity,
        "token_count": function.token_count,
        "max_nesting_depth": function.max_nesting_depth,
        "language": function.analysis_language,
    }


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
    extensions = lizard.get_extensions(["ND"])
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
    functions = [
        metrics(function, source)
        for info in file_infos
        for function in info.function_list
    ]
    functions.sort(
        key=lambda item: (
            item["source_file_name"],
            item["start_line"],
            item["method_name"],
        )
    )
    payload = {
        "tool": "lizard",
        "version": lizard_version,
        "source": str(source),
        "languages": sorted(languages),
        "files_analyzed": len(files),
        "functions_analyzed": len(functions),
        "functions": functions,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False) + "\n")
    print(f"Lizard: indexed {len(functions)} functions -> {output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
