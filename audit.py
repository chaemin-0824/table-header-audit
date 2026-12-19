"""Audit table elements from a page-by-page Document Parse cache."""

import argparse
import json
import math
import sys
from collections import Counter
from pathlib import Path

from table_headers import NeedsReview, check_table


def _category(element: dict) -> str:
    value = element.get("category")
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a nonempty category on every element")
    return value.strip().lower()


def _context_text(elements: list[dict], index: int, categories: tuple[str, ...]) -> str:
    if not 0 <= index < len(elements):
        return ""
    element = elements[index]
    if _category(element) not in categories:
        return ""
    content = element.get("content")
    if isinstance(content, dict):
        for field in ("markdown", "text"):
            value = content.get(field)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return ""


def _audit_table_element(elements: list[dict], index: int, *, preview: bool) -> dict:
    content = elements[index].get("content")
    if not isinstance(content, dict):
        raise NeedsReview("missing_content")
    for field in ("html", "markdown"):
        value = content.get(field)
        if not isinstance(value, str) or not value.strip():
            raise NeedsReview(f"missing_{field}")

    table = check_table(content["html"], content["markdown"])

    # A merged heading may cover two different body columns. Keeping their
    # positions is essential even if both have exactly the same name.
    path_counts = Counter(table.columns)
    repeated_columns = [i for i, path in enumerate(table.columns) if path_counts[path] > 1]
    result = {
        "status": "single_header" if table.header_rows == 1 else "aligned",
        "header_rows": table.header_rows,
        "body_rows": len(table.rows),
    }
    if repeated_columns:
        result.update(status="review", reason="repeated_columns", repeated_columns=repeated_columns)
    if preview:
        caption = _context_text(elements, index - 1, ("caption",))
        if caption and index >= 2 and _category(elements[index - 2]) in (
            "table", "figure", "image", "chart"
        ):
            caption = ""
        result["preview"] = {
            "caption": caption,
            "columns": table.columns,
            "rows": table.rows,
            "body_spans": table.body_spans,
            "following": _context_text(elements, index + 1, ("paragraph", "list")),
        }
    return result


def audit(cache: dict, *, preview: bool = False) -> dict:
    """Visit every table once. Don't confuse failed API calls with empty pages."""
    if not isinstance(cache, dict) or not isinstance(cache.get("pages"), list):
        raise ValueError("Expected a cache with a pages array")
    failures = cache.get("failed_pages", [])
    if not isinstance(failures, list):
        raise ValueError("Expected a failed_pages array")
    seen_pages = set()
    for record in cache["pages"] + failures:
        if not isinstance(record, dict):
            raise ValueError("Each pages or failed_pages entry must be an object with a page number")
        page = record.get("page")
        if type(page) is not int or page < 1 or page in seen_pages:
            raise ValueError("Expected unique positive page numbers")
        seen_pages.add(page)

    tables = []
    for record in cache["pages"]:
        elements = record.get("elements")
        if not isinstance(elements, list) or not all(isinstance(e, dict) for e in elements):
            raise ValueError("Expected an elements array of objects")
        for index, element in enumerate(elements):
            if _category(element) != "table":
                continue
            try:
                result = _audit_table_element(elements, index, preview=preview)
            except NeedsReview as exc:
                result = {"status": "review", "reason": str(exc), **exc.position}
            tables.append({"page": record["page"], "element_index": index, **result})

    return {
        "pages": len(cache["pages"]),
        "failed_pages": [failure["page"] for failure in failures],
        "counts": dict(Counter(table["status"] for table in tables)),
        "tables": tables,
    }


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    # A duplicate "pages" field would silently discard part of the document.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate JSON field")
    return fields


def _finite_number(token: str) -> float:
    # This also catches otherwise valid literals that overflow a float, e.g. 1e999.
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Non-finite numbers are unsupported")
    return value


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cache", type=Path, help="UTF-8 JSON cache")
    parser.add_argument(
        "--preview", action="store_true", help="include cell values and nearby text"
    )
    args = parser.parse_args()
    try:
        cache = json.loads(
            args.cache.read_text(encoding="utf-8-sig"),
            object_pairs_hook=_unique_fields,
            parse_constant=_finite_number,
            parse_float=_finite_number,
        )
        result = audit(cache, preview=args.preview)
        output = (json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    except OSError:
        parser.error("Could not read the input file")
    except RecursionError:
        parser.error("JSON nesting exceeds the parser limit")
    except UnicodeDecodeError:
        parser.error("Expected a UTF-8 input file")
    except UnicodeEncodeError:
        parser.error("Output contains an invalid Unicode character")
    except ValueError as exc:
        parser.error(str(exc))
    sys.stdout.buffer.write(output)
    return 1 if result["failed_pages"] or result["counts"].get("review") else 0


if __name__ == "__main__":
    sys.exit(main())
