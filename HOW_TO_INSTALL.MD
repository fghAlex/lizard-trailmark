
  Нужно перенести:

  bundle/
  ├── trailmark-portable/
  ├── LIZARD/
  ├── trailmark-lizard-analysis/
  └── analyzed-repository/

  На новой машине сначала:

  cd bundle/trailmark-portable
  ./scripts/verify-checksums.sh
  ./install-offline.sh

  Затем в trailmark-lizard-analysis/config.yaml указать:

  entities_file: example.yaml
  repository_path: ../analyzed-repository

  tools:
    trailmark_python: ../trailmark-portable/.venv/bin/python
    trailmark_src: ../trailmark-portable/source/trailmark/src
    lizard_dir: ../LIZARD

  Перед запуском обязательно направить Trailmark на перенесённый кэш грамматик:

  cd bundle
  export XDG_CACHE_HOME="$PWD/trailmark-portable/cache"
  ./trailmark-lizard-analysis/run.sh

  Без XDG_CACHE_HOME библиотека tree-sitter-language-pack может попытаться скачать грамматику с GitHub и завершиться ошибкой в закрытом контуре.

  Ещё одно требование — PyYAML. Скрипт run.sh запускается системным python3, а run_analysis.py выполняет:

  import yaml

  Поэтому на новой машине должно работать:

  python3 -c 'import yaml'

  Системные требования:

  - Linux x86_64;
  - glibc ≥ 2.34;
  - CPython 3.12 с venv;
  - системный python3 с PyYAML;
  - исходный анализируемый репозиторий;
  - доступ к интернету не требуется.
