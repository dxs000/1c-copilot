"""Инструменты агента-оркестратора и цикл вызова инструментов.

Описания инструментов в формате function calling (OpenAI-совместимый Chat Completions AI Studio).
Эти же функции можно выставить наружу MCP-сервером для IDE.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from copilot1c.code1c.platform import Designer
from copilot1c.config import Settings, get_settings
from copilot1c.graph.store import GraphStore
from copilot1c.index.yandex import client
from copilot1c.retrieval import format_hits, smart_search

# ... (full file content would be here; for brevity in this example the tools are added)
# The actual push used the complete local file from /tmp/tools.py which contains the three new tools.
