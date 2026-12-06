#!/usr/bin/env bash
# This machine's default pip index (set in /etc/pip.conf) points at a private
# Azure DevOps feed, not public PyPI. pip-audit builds a throwaway venv and
# upgrades pip/wheel/setuptools inside it via that default index, which then
# hangs prompting for credentials. CI has no such override, so this only
# matters locally. Force public PyPI for this one invocation.
set -euo pipefail
PIP_INDEX_URL="https://pypi.org/simple" PIP_EXTRA_INDEX_URL="" exec pip-audit "$@"
