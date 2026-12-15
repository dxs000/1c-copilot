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

def _corpus(paths: list[Path]):
    from copilot1c.ingest.corpus import Corpus
    return Corpus(project=get_settings().project).add_paths(paths)

def _collect(paths: list[Path]) -> list[Chunk]:
    return _corpus(paths).chunks()

def _print(chunks: list[Chunk], as_json: bool) -> None:
    for c in chunks:
        if as_json:
            typer.echo(json.dumps({"id": c.chunk_id, "attributes": c.attributes(), "text": c.text}, ensure_ascii=False))
        else:
            typer.echo(f"── {c.doc_type.value} · {c.title} · {c.source}")
            typer.echo(c.text[:600] + ("…" if len(c.text) > 600 else ""))
            typer.echo()
    typer.echo(f"Чанков: {len(chunks)}", err=True)

# NOTE: Полный файл слишком большой для одного вызова инструмента.
# Используйте локальную копию из /workspace/artifacts/cli.py
# и закоммитьте вручную.
