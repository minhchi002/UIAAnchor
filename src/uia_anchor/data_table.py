"""Local CSV and optional Excel (.xlsx) table helpers for data-driven macros.

Reads literal cell values only (no macro execution and no formula evaluation).
CSV uses Python's standard library with ``utf-8-sig`` encoding for Excel compatibility.
``.xlsx`` requires the optional ``openpyxl`` package (``pip install -e '.[excel]'``).
"""

from __future__ import annotations

import csv
import importlib.util
import os
from pathlib import Path
from typing import Any

from uia_anchor.variables import TableRow


class TableError(RuntimeError):
    """Raised when reading or writing a CSV/XLSX data table fails."""


def excel_available() -> bool:
    try:
        return importlib.util.find_spec("openpyxl") is not None
    except Exception:
        return False


def _parse_row_range(row_range: str, total: int) -> tuple[int, int]:
    """Parse 1-based inclusive range such as ``'2-5'`` or ``'3'`` into 0-based slice bounds."""
    spec = (row_range or "").strip()
    if not spec:
        return 0, total
    if "-" in spec:
        start_s, end_s = spec.split("-", 1)
        start = int(start_s.strip()) if start_s.strip() else 1
        end = int(end_s.strip()) if end_s.strip() else total
    else:
        start = int(spec)
        end = start
    if start < 1 or end < start:
        raise TableError(f"Invalid row range: {row_range!r}")
    return max(0, start - 1), min(total, end)


def _rows_from_matrix(matrix: list[list[Any]], *, has_header: bool, row_range: str = "") -> list[TableRow]:
    if not matrix:
        return []
    if has_header:
        headers = [str(cell).strip() if cell is not None and str(cell).strip() else f"col_{idx}" for idx, cell in enumerate(matrix[0])]
        body = matrix[1:]
    else:
        max_len = max(len(r) for r in matrix)
        headers = [f"col_{idx}" for idx in range(max_len)]
        body = matrix
    start_idx, end_idx = _parse_row_range(row_range, len(body))
    rows: list[TableRow] = []
    for raw_row in body[start_idx:end_idx]:
        vals = list(raw_row)
        if len(vals) < len(headers):
            vals.extend([""] * (len(headers) - len(vals)))
        rows.append(TableRow(headers, [("" if v is None else v) for v in vals[: len(headers)]]))
    return rows


def load_table(
    path: str | os.PathLike[str],
    *,
    sheet: str = "",
    has_header: bool = True,
    row_range: str = "",
) -> list[TableRow]:
    """Load rows from a local ``.csv`` or ``.xlsx`` file as ``TableRow`` entries."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise TableError(f"Table file not found: {source}")
    suffix = source.suffix.casefold()
    if suffix == ".csv":
        try:
            with source.open("r", encoding="utf-8-sig", newline="") as fh:
                matrix = [row for row in csv.reader(fh)]
        except Exception as exc:
            raise TableError(f"Failed to read CSV {source}: {exc}") from exc
        return _rows_from_matrix(matrix, has_header=has_header, row_range=row_range)
    if suffix in (".xlsx", ".xlsm"):
        if not excel_available():
            raise TableError("openpyxl is not installed (install extra: pip install -e '.[excel]')")
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.load_workbook(source, read_only=True, data_only=True, keep_vba=False)
            try:
                if sheet:
                    if sheet not in wb.sheetnames:
                        raise TableError(f"Sheet {sheet!r} not found in {source}")
                    ws = wb[sheet]
                else:
                    ws = wb.active
                matrix = [list(row) for row in ws.iter_rows(values_only=True)]
            finally:
                wb.close()
        except TableError:
            raise
        except Exception as exc:
            raise TableError(f"Failed to read Excel {source}: {exc}") from exc
        return _rows_from_matrix(matrix, has_header=has_header, row_range=row_range)
    raise TableError(f"Unsupported table format {suffix!r} (expected .csv or .xlsx)")


def _extract_headers_and_rows(rows: list[Any]) -> tuple[list[str], list[list[Any]]]:
    if not rows:
        return [], []
    first = rows[0]
    if isinstance(first, TableRow):
        headers = list(first.columns)
    elif isinstance(first, dict):
        headers = [str(k) for k in first.keys()]
    elif isinstance(first, (list, tuple)):
        return [], [list(r) for r in rows]
    else:
        return ["value"], [[r] for r in rows]
    data: list[list[Any]] = []
    for row in rows:
        if isinstance(row, dict):
            data.append([row.get(col, "") for col in headers])
        elif isinstance(row, (list, tuple)):
            vals = list(row)
            if len(vals) < len(headers):
                vals.extend([""] * (len(headers) - len(vals)))
            data.append(vals[: len(headers)])
        else:
            data.append([row])
    return headers, data


def export_csv(path: str | os.PathLike[str], rows: list[Any]) -> Path:
    """Write rows to a UTF-8-SIG CSV file."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    headers, data = _extract_headers_and_rows(rows)
    try:
        with target.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.writer(fh)
            if headers:
                writer.writerow(headers)
            for row in data:
                writer.writerow(row)
    except Exception as exc:
        raise TableError(f"Failed to write CSV {target}: {exc}") from exc
    return target


def write_table(
    path: str | os.PathLike[str],
    rows: list[Any],
    *,
    sheet: str = "",
) -> Path:
    """Write rows to ``.csv`` or ``.xlsx``."""
    target = Path(path).expanduser()
    suffix = target.suffix.casefold()
    if suffix == ".csv":
        return export_csv(target, rows)
    if suffix == ".xlsx":
        if not excel_available():
            raise TableError("openpyxl is not installed (install extra: pip install -e '.[excel]')")
        target.parent.mkdir(parents=True, exist_ok=True)
        headers, data = _extract_headers_and_rows(rows)
        try:
            import openpyxl  # type: ignore

            wb = openpyxl.Workbook()
            ws = wb.active
            if sheet:
                ws.title = sheet[:31]
            if headers:
                ws.append(headers)
            for row in data:
                ws.append(row)
            wb.save(target)
        except Exception as exc:
            raise TableError(f"Failed to write Excel {target}: {exc}") from exc
        return target
    raise TableError(f"Unsupported output table format {suffix!r} (expected .csv or .xlsx)")


def append_row(
    path: str | os.PathLike[str],
    row_values: list[Any],
    *,
    sheet: str = "",
) -> Path:
    """Append one row to an existing or new ``.csv`` or ``.xlsx`` file."""
    target = Path(path).expanduser()
    suffix = target.suffix.casefold()
    target.parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".csv":
        try:
            with target.open("a", encoding="utf-8-sig", newline="") as fh:
                csv.writer(fh).writerow(list(row_values))
        except Exception as exc:
            raise TableError(f"Failed to append CSV {target}: {exc}") from exc
        return target
    if suffix == ".xlsx":
        if not excel_available():
            raise TableError("openpyxl is not installed (install extra: pip install -e '.[excel]')")
        try:
            import openpyxl  # type: ignore

            if target.is_file():
                wb = openpyxl.load_workbook(target)
                ws = wb[sheet] if (sheet and sheet in wb.sheetnames) else wb.active
            else:
                wb = openpyxl.Workbook()
                ws = wb.active
                if sheet:
                    ws.title = sheet[:31]
            ws.append(list(row_values))
            wb.save(target)
        except Exception as exc:
            raise TableError(f"Failed to append Excel {target}: {exc}") from exc
        return target
    raise TableError(f"Unsupported table format {suffix!r} (expected .csv or .xlsx)")
