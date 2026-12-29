"""Lê tabelas de estoque e cotações com rastreabilidade de arquivo e linha."""
import csv
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

MAX_ROWS = 20_000
MAX_COLUMNS = 128
MAX_WORKBOOK_BYTES = 100 * 1024 * 1024


@dataclass(frozen=True)
class TableRow:
    filename: str
    line: int
    fields: dict[str, Any]
    worksheet: str | None

    @property
    def source(self) -> str:
        file = file_origin(self.filename, self.line, self.worksheet)["arquivo"]
        return f"{file}, linha {self.line}"


def file_origin(filename: str, line: int, worksheet: str | None) -> dict[str, str | int]:
    if worksheet is None:
        return {"arquivo": filename, "linha": line}
    return {"arquivo": f"{filename} [{worksheet}]", "linha": line, "nome_arquivo": filename, "aba": worksheet}


def _csv_rows(contents: bytes) -> Iterator[tuple[int, list[Any], str | None]]:
    content = contents.decode("utf-8-sig")
    first_line = next((line for line in StringIO(content) if line.strip()), "")
    if not first_line:
        return
    delimiter = csv.Sniffer().sniff(first_line, delimiters=",;").delimiter
    reader = csv.reader(StringIO(content, newline=""), delimiter=delimiter, strict=True)
    while True:
        line = reader.line_num + 1
        values = next(reader, None)
        if values is None:
            break
        yield line, values, None


def _xlsx_rows(contents: bytes) -> Iterator[tuple[int, list[Any], str]]:
    with ZipFile(BytesIO(contents)) as archive:
        if sum(member.file_size for member in archive.infolist()) > MAX_WORKBOOK_BYTES:
            raise ValueError("O XLSX excede o limite de 100 MB de conteúdo descompactado.")
    workbook = load_workbook(BytesIO(contents), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = workbook.active
        if sheet is None or not hasattr(sheet, "iter_rows"):
            raise ValueError("O XLSX precisa ter uma aba ativa de dados.")
        sheet.reset_dimensions()
        for line, cells in enumerate(sheet.iter_rows(), 1):
            values = [cell.value for cell in cells]
            while values and values[-1] is None:
                values.pop()
            if any(cell.data_type in {"f", "e"} for cell in cells):
                raise ValueError(f"Linha {line} contém fórmula ou erro de planilha. Envie os valores calculados.")
            yield line, values, sheet.title
    finally:
        workbook.close()


def read_table(filename: str, contents: bytes, required: set[str], *, aliases: dict[str, str] | None = None) -> Iterator[TableRow]:
    columns: list[str] | None = None
    suffix = Path(filename).suffix.casefold()
    if suffix not in {".csv", ".xlsx"}:
        raise ValueError(f"{filename}: envie um CSV UTF-8 ou um XLSX.")
    rows = _csv_rows(contents) if suffix == ".csv" else _xlsx_rows(contents)
    try:
        for line, values, worksheet in rows:
            if line > MAX_ROWS + 1 or len(values) > MAX_COLUMNS:
                raise ValueError(f"Use até {MAX_ROWS} linhas de dados e {MAX_COLUMNS} colunas por arquivo.")
            if not any(value is not None and str(value).strip() for value in values):
                continue
            if columns is None:
                columns = [value.strip().casefold() if isinstance(value, str) else "" for value in values]
                if aliases:
                    columns = [aliases.get(column, column) for column in columns]
                if not all(columns) or len(set(columns)) != len(columns):
                    raise ValueError(f"Linha {line}: use cabeçalhos preenchidos e distintos.")
                missing = sorted(required.difference(columns))
                if missing:
                    raise ValueError(f"Colunas obrigatórias ausentes: {', '.join(missing)}.")
                continue
            if len(values) > len(columns) or (suffix == ".csv" and len(values) != len(columns)):
                raise ValueError(f"Linha {line}: número de campos diferente do cabeçalho.")
            values = values + [None] * (len(columns) - len(values))
            yield TableRow(filename, line, dict(zip(columns, values, strict=True)), worksheet)
        if columns is None:
            raise ValueError("O arquivo não contém cabeçalho.")
    except UnicodeDecodeError as exc:
        raise ValueError(f"{filename}: use CSV codificado em UTF-8.") from exc
    except (BadZipFile, InvalidFileException, KeyError, OSError, ParseError, csv.Error) as exc:
        raise ValueError(f"{filename}: arquivo inválido ou ilegível.") from exc
    except ValueError as exc:
        raise ValueError(f"{filename}: {exc}") from exc
