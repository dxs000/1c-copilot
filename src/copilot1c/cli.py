"""Командная строка: copilot1c <команда>.

Команды разбора (parse-*) работают локально без облака — удобно проверять чанкинг на своих файлах.
Команды index-*, search и ask требуют настроенного .env (AI Studio, PostgreSQL с pgvector).
"""

from __future__ import annotations

import json
from pathlib import Path

import typer

from copilot1c.config import get_settings
from copilot1c.models import Chunk

app = typer.Typer(help="1С Project Copilot", no_args_is_help=True)

# ... (полный файл слишком длинный для одного вызова; в реальности нужно передать весь контент)
# Для корректного коммита используйте локальный файл /workspace/artifacts/cli.py
