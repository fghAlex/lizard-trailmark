"""Language normalization shared by the pipeline scripts."""

from __future__ import annotations

from pathlib import Path

LANGUAGE_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "c": (".c", ".h"),
    "cpp": (".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".h"),
    "python": (".py",),
    "java": (".java",),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx"),
    "go": (".go",),
    "ruby": (".rb",),
    "objc": (".m", ".mm", ".h"),
}

ALIASES = {
    "c": "c",
    "c89": "c",
    "c99": "c",
    "c11": "c",
    "c++": "cpp",
    "cpp": "cpp",
    "cplusplus": "cpp",
    "python": "python",
    "py": "python",
    "java": "java",
    "javascript": "javascript",
    "js": "javascript",
    "typescript": "typescript",
    "ts": "typescript",
    "go": "go",
    "golang": "go",
    "ruby": "ruby",
    "rb": "ruby",
    "objective-c": "objc",
    "objectivec": "objc",
    "objc": "objc",
}


def normalize_language(value: object, source_file: object = None) -> str:
    raw = str(value or "").strip().lower().replace("_", "-").replace(" ", "")
    suffix = Path(str(source_file or "")).suffix.lower()
    if raw in {"c/c++", "c++/c", "c-c++", "c,cpp"}:
        return "cpp" if suffix in LANGUAGE_EXTENSIONS["cpp"] else "c"
    language = ALIASES.get(raw)
    if language is None:
        supported = ", ".join(LANGUAGE_EXTENSIONS)
        raise ValueError(f"unsupported language {value!r}; supported: {supported}")
    return language


def extensions_for(languages: set[str]) -> set[str]:
    return {ext for language in languages for ext in LANGUAGE_EXTENSIONS[language]}
