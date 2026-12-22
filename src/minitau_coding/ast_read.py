"""Lightweight Python AST outline and symbol extraction for token-saving reads."""

from __future__ import annotations

import ast

_MAX_DOCSTRING_CHARS = 100


def _normalize_lf(source: str) -> str:
    return source.replace("\r\n", "\n").replace("\r", "\n")


def _node_span(
    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[int, int]:
    """Return 1-based (start_line, end_line) inclusive, including decorators."""
    start = node.decorator_list[0].lineno if node.decorator_list else node.lineno
    end = node.end_lineno if node.end_lineno is not None else node.lineno
    return start, end


def _first_docstring_line(
    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
) -> str | None:
    doc = ast.get_docstring(node)
    if not doc:
        return None
    first = doc.strip().splitlines()[0].strip()
    if not first:
        return None
    if len(first) > _MAX_DOCSTRING_CHARS:
        return f"{first[: _MAX_DOCSTRING_CHARS - 3]}..."
    return first


def _format_func_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args_text = ast.unparse(node.args)
    ret_text = f" -> {ast.unparse(node.returns)}" if node.returns is not None else ""
    return f"{prefix} {node.name}({args_text}){ret_text}:"


def _format_class_header(node: ast.ClassDef) -> str:
    parts = [ast.unparse(base) for base in node.bases]
    parts.extend(
        f"{kw.arg}={ast.unparse(kw.value)}" if kw.arg else f"**{ast.unparse(kw.value)}"
        for kw in node.keywords
    )
    bases = f"({', '.join(parts)})" if parts else ""
    return f"class {node.name}{bases}:"


def _count_imports(tree: ast.Module) -> int:
    return sum(
        1 for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))
    )


def format_python_outline(source: str, *, path: str) -> str:
    """Parse Python AST and return a compact skeleton with exact 1-based line ranges.

    Raises ValueError on SyntaxError so callers can fall back to normal reading.
    """
    normalized = _normalize_lf(source)
    try:
        tree = ast.parse(normalized, filename=path)
    except SyntaxError as exc:
        line_info = f" (line {exc.lineno})" if exc.lineno is not None else ""
        raise ValueError(f"Invalid Python syntax in {path}: {exc.msg}{line_info}") from exc

    total_lines = len(normalized.split("\n"))
    import_count = _count_imports(tree)
    import_label = "import" if import_count == 1 else "imports"
    lines: list[str] = [
        f"Outline of {path} ({total_lines} lines, {import_count} {import_label})"
    ]

    found_any = False
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            found_any = True
            start, end = _node_span(node)
            lines.append(f"{_format_class_header(node)}  # L{start}-L{end}")
            doc = _first_docstring_line(node)
            if doc:
                lines.append(f'  """{doc}"""')
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    m_start, m_end = _node_span(item)
                    lines.append(f"  {_format_func_signature(item)}  # L{m_start}-L{m_end}")
                    m_doc = _first_docstring_line(item)
                    if m_doc:
                        lines.append(f'    """{m_doc}"""')
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found_any = True
            start, end = _node_span(node)
            lines.append(f"{_format_func_signature(node)}  # L{start}-L{end}")
            doc = _first_docstring_line(node)
            if doc:
                lines.append(f'  """{doc}"""')

    if not found_any:
        lines.append("(no top-level classes or functions)")

    return "\n".join(lines)


def _available_top_level_symbols(tree: ast.Module) -> list[str]:
    names: list[str] = []
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.append(node.name)
    return names


def extract_python_symbol(source: str, symbol: str) -> tuple[int, int, str]:
    """Locate a top-level function/class or dotted ClassName.method_name.

    Returns (start_line, end_line, sliced_text_with_line_range) using 1-based
    inclusive line numbers (including decorators if present).
    Raises ValueError with available symbols if not found or syntax invalid.
    """
    target_symbol = symbol.strip()
    if not target_symbol:
        raise ValueError("symbol must be a non-empty name")

    normalized = _normalize_lf(source)
    try:
        tree = ast.parse(normalized)
    except SyntaxError as exc:
        line_info = f" (line {exc.lineno})" if exc.lineno is not None else ""
        raise ValueError(f"Invalid Python syntax: {exc.msg}{line_info}") from exc

    available = _available_top_level_symbols(tree)
    available_hint = ", ".join(available) if available else "(none)"

    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef | None = None
    if "." in target_symbol:
        parts = target_symbol.split(".")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise ValueError(
                f"Invalid symbol {target_symbol!r}. Use 'Name' or 'ClassName.method'. "
                f"Available top-level symbols: {available_hint}"
            )
        class_name, method_name = parts
        class_node: ast.ClassDef | None = None
        for item in tree.body:
            if isinstance(item, ast.ClassDef) and item.name == class_name:
                class_node = item
        if class_node is None:
            raise ValueError(
                f"Class {class_name!r} not found. Available top-level symbols: {available_hint}"
            )
        methods: list[str] = []
        for member in class_node.body:
            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.append(member.name)
                if member.name == method_name:
                    node = member
        if node is None:
            methods_hint = ", ".join(methods) if methods else "(none)"
            raise ValueError(
                f"Method {method_name!r} not found in class {class_name!r}. "
                f"Available methods: {methods_hint}"
            )
    else:
        for item in tree.body:
            if (
                isinstance(item, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and item.name == target_symbol
            ):
                node = item
        if node is None:
            raise ValueError(
                f"Symbol {target_symbol!r} not found. "
                f"Available top-level symbols: {available_hint}"
            )

    start_line, end_line = _node_span(node)
    all_lines = normalized.split("\n")
    snippet = "\n".join(all_lines[start_line - 1 : end_line])
    header = f"# {target_symbol} (L{start_line}-L{end_line})\n"
    return start_line, end_line, f"{header}{snippet}"
