<!--
Copyright 2026 Terradue

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# CWL to OGC API - Records

[![PyPI - Version](https://img.shields.io/pypi/v/cwl2ogcrecords.svg)](https://pypi.org/project/cwl2ogcrecords)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/cwl2ogcrecords.svg)](https://pypi.org/project/cwl2ogcrecords)
[![GitHub Actions Workflow Status](https://img.shields.io/github/actions/workflow/status/transpiler-mate/cwl2ogcrecords/package.yaml?branch=develop&event=push&label=build&logo=githubactions)](https://github.com/transpiler-mate/cwl2ogcrecords/actions/workflows/package.yaml?query=branch%3Adevelop)
[![Code coverage](https://img.shields.io/codecov/c/github/transpiler-mate/cwl2ogcrecords/develop?logo=codecov)](https://app.codecov.io/gh/transpiler-mate/cwl2ogcrecords/tree/develop)

CWL to OGC API - Records Transpiler-Mate Plugin.

> [!IMPORTANT]
> Starting with version 0.4.0, Python 3.10 support has been removed because it has
> reached end of life (EOL). Python 3.15 is now supported.

## Project conventions

This project is templated a Hatch-based Python package with:

- Apache-2.0 license
- Keep a Changelog-compatible `CHANGELOG.md`
- Diátaxis documentation under `docs/`
- top-level `mkdocs.yaml`
- Taskfile integration with `Terradue/taskfile-utils`
- GitHub Actions CI

## Documentation

Project documentation is published at: https://Transpiler-Mate.github.io/cwl2ogcrecords/

## Contribute

Submit a [Github issue](https://github.com/Transpiler-Mate/cwl2ogcrecords/issues) if you have comments or suggestions.

### Local quality checks

Install [Hatch](https://hatch.pypa.io/) and [Taskfiles](https://taskfile.dev/docs/guide) then install the Git hook:

```console
task quality:pre-commit:install
```

Every commit runs Ruff (including the configured McCabe complexity limit),
Ruff formatting, strict mypy checks, and the pytest suite.

Run the complete hook explicitly with:

```console
task quality:pre-commit:run

## License

[![Apache License, Version 2.0](https://img.shields.io/badge/license-Apache%20License%202.0-blue)](https://www.apache.org/licenses/LICENSE-2.0)
