import unittest

from table_headers import NeedsReview, check_table


def table(head, body):
    return f"<table><thead>{head}</thead><tbody>{body}</tbody></table>"


class HeaderTests(unittest.TestCase):
    def test_nonbreaking_space_and_unicode_line_separator_stay_in_one_cell(self):
        html = table("<tr><td>Net&nbsp;cost</td></tr>", "<tr><td>10 EUR</td></tr>")
        result = check_table(html, "|Net cost|\r\n|---|\r\n|10\u2028EUR|")
        self.assertEqual(result.rows, [["10 EUR"]])

    def test_markdown_line_breaks_cannot_be_folded_into_a_cell(self):
        html = table("<tr><th>A</th></tr>", "<tr><td>10 EUR</td></tr>")
        for newline in ("\n", "\r\n", "\r"):
            with self.subTest(newline=newline):
                markdown = newline.join(["|A|", "|---|", "|10 EUR|"])
                self.assertEqual(check_table(html, markdown).rows, [["10 EUR"]])
                with self.assertRaisesRegex(NeedsReview, "unsupported_markdown"):
                    check_table(html, markdown.replace("10 EUR", "10" + newline + "EUR"))

    def test_html_break_variants_preserve_both_parts_of_a_label(self):
        for tag in ("<br>", "<br/>", "<BR />"):
            with self.subTest(tag=tag):
                html = table(f"<tr><th>Cost{tag}USD</th></tr>", "<tr><td>5</td></tr>")
                result = check_table(html, "|Cost USD|\n|---|\n|5|")
                self.assertEqual(result.columns, [("Cost USD",)])

    def test_three_levels_preserve_distinct_equal_labels(self):
        html = table(
            '<tr><td rowspan="3">Part</td><td colspan="2">2025</td></tr>'
            '<tr><td colspan="2">May</td></tr>'
            '<tr><td>May</td><td>Cost<br>EUR</td></tr>',
            '<tr><td>01</td><td>-</td><td>1,234</td></tr>',
        )
        markdown = """
        | Part | 2025 | 2025 |
        | :--- | :---: | ---: |
        | Part | May | May |
        | Part | May | Cost EUR |
        | 01 | - | 1,234 |
        """
        output = check_table("<br>" + html, markdown)
        self.assertEqual(output.header_rows, 3)
        self.assertEqual(
            output.columns, [("Part",), ("2025", "May", "May"), ("2025", "May", "Cost EUR")]
        )
        self.assertEqual(output.rows, [["01", "-", "1,234"]])

    def test_true_empty_and_merged_body_cells_are_distinguishable(self):
        html = table(
            "<tr><th>A</th><th>B</th><th>C</th></tr>",
            '<tr><td rowspan="2" colspan="2">007</td><td></td></tr>'
            '<tr><td>0</td></tr>',
        )
        md = "|A|B|C|\n|---|---|---|\n|007|007||\n|007|007|0|"
        result = check_table(html, md)
        self.assertEqual(result.rows, [["007", None, ""], [None, None, "0"]])
        self.assertEqual(
            result.body_spans, [{"row": 0, "column": 0, "rowspan": 2, "colspan": 2}]
        )

    def test_mismatch_inside_a_merged_body_cell_is_checked_before_collapsing(self):
        html = table(
            "<tr><th>A</th><th>B</th></tr>",
            '<tr><td rowspan="2" colspan="2">17</td></tr><tr></tr>',
        )
        with self.assertRaisesRegex(NeedsReview, "body_mismatch") as caught:
            check_table(html, "|A|B|\n|---|---|\n|17|17|\n|17|71|")
        self.assertEqual(caught.exception.position, {"row": 1, "column": 1})

    def test_a_nested_table_is_not_an_extra_header_level(self):
        nested = table("<tr><th>X</th></tr>", "<tr><td>1</td></tr>")
        for outer in [
            table(f"<tr><td>{nested}</td></tr>", "<tr><td>1</td></tr>"),
            table("<tr><th>X</th></tr>", f"<tr><td>{nested}</td></tr>"),
            nested + nested,
        ]:
            with self.subTest(html=outer), self.assertRaisesRegex(NeedsReview, "multiple_tables"):
                check_table(outer, "|X|\n|---|\n|1|")

    def test_invalid_spans_never_move_a_value_to_the_next_open_column(self):
        cases = {
            "invalid_span": '<tr><td colspan="0">A</td></tr>',
            "oversize_grid": '<tr><td colspan="99999">A</td></tr>',
            "span_outside_section": '<tr><td rowspan="2">A</td></tr>',
            "overlapping_cells": (
                '<tr><td>A</td><td rowspan="2">B</td></tr>'
                '<tr><td colspan="2">C</td></tr>'
            ),
            "ragged_grid": '<tr><td>A</td><td>B</td></tr><tr><td>C</td></tr>',
        }
        for reason, head in cases.items():
            with self.subTest(reason=reason), self.assertRaisesRegex(NeedsReview, reason):
                check_table(table(head, "<tr><td>7</td></tr>"), "|A|\n|---|\n|7|")

    def test_mixed_case_span_cannot_be_silently_ignored(self):
        body = "<tr><td>1</td></tr>"
        md = "|A|\n|---|\n|1|"
        with self.assertRaisesRegex(NeedsReview, "shape_mismatch"):
            check_table(table('<tr><th COLSPAN="2">A</th></tr>', body), md)
        with self.assertRaisesRegex(NeedsReview, "invalid_span"):
            check_table(table('<tr><td COLSPAN="2" colspan="1">A</td></tr>', body), md)

    def test_single_header_still_checks_markup_and_values(self):
        html = table("<tr><td>A</td></tr>", "<tr><td>1</td></tr>")
        md = "|A|\n|---|\n|1|"
        for source, output, reason in [
            (html[:-1], md, "unsupported_html"),
            (html.replace("A", "\ud800"), md, "unsupported_html"),
            ("Unit: mm" + html, md, "text_outside_cells"),
            (html, md.replace("A", "B"), "header_mismatch"),
            (html, md.replace("1", "2"), "body_mismatch"),
            (html, md + "\n|2|", "shape_mismatch"),
            (html, md.replace("---", "abc"), "invalid_separator"),
            (html, md.replace("1", r"1\|2"), "unsupported_markdown"),
            (html.replace("A", ""), md.replace("A", ""), "blank_header"),
        ]:
            with self.subTest(reason=reason), self.assertRaisesRegex(NeedsReview, reason):
                check_table(source, output)
