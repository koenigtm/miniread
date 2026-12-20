"""Unit tests for the M7 HTML-to-text renderer."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

from miniread.render import (
    ExternalRendererError,
    RenderedArticle,
    extract_links,
    render_builtin,
    render_html,
    render_html_builtin,
    run_external_renderer,
)


def test_render_paragraphs_br_whitespace_and_entities() -> None:
    html = (
        "<p>Hello   <b>wide</b>\n world &amp; friends.</p>"
        "<p>Second&nbsp;line&mdash;caf&eacute; &#233;.</p>"
        "<p>a<br>b<br><br>c</p>"
    )
    rendered = render_builtin(html)
    assert isinstance(rendered, RenderedArticle)
    assert rendered.renderer == "builtin"
    assert rendered.warning == ""
    assert rendered.text == (
        "Hello wide world & friends.\n\n"
        "Second line—café é.\n\n"
        "a\nb\n\nc"
    )
    assert rendered.links == ()
    assert render_html_builtin(html) == rendered


def test_render_lists_ordered_unordered_and_nested() -> None:
    html = (
        "<ul><li>alpha</li><li>beta<ul><li>nested one</li>"
        "<li>nested two</li></ul></li></ul>"
        "<ol><li>first</li><li>second</li><li>third</li></ol>"
    )
    text = render_builtin(html).text
    lines = text.split("\n")
    assert lines[:2] == ["- alpha", "- beta"]
    assert "  - nested one" in lines
    assert "  - nested two" in lines
    assert lines.index("1. first") < lines.index("2. second") < lines.index("3. third")
    # Nested list lines are indented two spaces per level.
    assert lines[2] == "  - nested one"
    assert lines[3] == "  - nested two"


def test_render_nested_blockquotes() -> None:
    html = (
        "<p>before</p>"
        "<blockquote>outer text<blockquote>inner text</blockquote>"
        "outer again</blockquote>"
        "<p>after</p>"
    )
    text = render_builtin(html).text
    assert "> outer text" in text
    assert "> > inner text" in text
    assert "> outer again" in text
    assert "before" in text and "after" in text
    # Blank lines separate the quoted paragraphs.
    assert "\n\n> > inner text" in text


def test_render_tables_as_linearised_text() -> None:
    html = (
        "<table>"
        "<tr><th>Name</th><th>Value</th></tr>"
        "<tr><td>One</td><td>1</td></tr>"
        "<tr><td>Two</td><td><b>2</b></td></tr>"
        "</table>"
    )
    text = render_builtin(html).text
    assert text.split("\n") == ["Name | Value", "One | 1", "Two | 2"]


def test_render_pre_preserves_whitespace_and_newlines() -> None:
    html = "<p>before</p><pre>  indented\n    more\n\n  end</pre><p>after</p>"
    text = render_builtin(html).text
    assert "  indented\n    more\n\n  end" in text
    assert text.startswith("before\n\n")
    assert text.endswith("\n\nafter")


def test_render_links_markers_footer_and_images() -> None:
    html = (
        '<p>See <a href="https://example.com/a">first</a> and '
        '<a href="https://example.com/b?x=1&amp;y=2">second</a>.</p>'
        '<p><img src="x.png" alt="A cat"> <img src="y.png"></p>'
        '<p><a href="">no link</a> <a>bare</a>'
        ' <a href="javascript:alert(1)">js</a></p>'
    )
    rendered = render_builtin(html)
    assert rendered.links == (
        "https://example.com/a",
        "https://example.com/b?x=1&y=2",
    )
    assert "first [1]" in rendered.text
    assert "second [2]" in rendered.text
    assert "[image: A cat]" in rendered.text
    assert "[image]" in rendered.text
    assert rendered.text.endswith(
        "Links:\n[1] https://example.com/a\n[2] https://example.com/b?x=1&y=2"
    )
    # A link without href stays plain text.
    assert "no link" in rendered.text and "no link [" not in rendered.text
    assert "bare" in rendered.text
    # External-renderer link extraction follows document order.
    assert extract_links(html) == rendered.links


def test_render_drops_script_style_and_ignores_comments() -> None:
    html = (
        "<p>visible</p>"
        "<script>if (a < b) { alert('no'); }</script>"
        "<style>.x { color: red; }</style>"
        "<!-- hidden comment -->"
        "<p>also visible</p>"
    )
    text = render_builtin(html).text
    assert text == "visible\n\nalso visible"
    assert "alert" not in text and "color" not in text
    assert "hidden" not in text


def test_render_malformed_html_and_void_elements_are_tolerant() -> None:
    html = (
        "<p>unclosed <b>bold"
        "<p>second paragraph"
        "<br>line"
        "<img src=x alt='pic'><hr>"
        "<ul><li>item one<li>item two</ul>"
        "<p>closing &amp; more &unknown; <a href='https://e'>link"
    )
    rendered = render_builtin(html)
    assert "unclosed bold" in rendered.text
    assert "second paragraph" in rendered.text
    assert "line" in rendered.text
    assert "[image: pic]" in rendered.text
    assert "- item one" in rendered.text
    assert "- item two" in rendered.text
    assert "closing & more" in rendered.text
    assert "https://e" in rendered.links


def test_render_empty_and_plain_text() -> None:
    assert render_builtin("").text == ""
    assert render_builtin(None).text == ""  # type: ignore[arg-type]
    assert render_builtin("just   plain\n text").text == "just plain text"


def test_external_renderer_success_uses_stdout_and_extracts_links(
    tmp_path: Path,
) -> None:
    script = tmp_path / "renderer.sh"
    script.write_text(
        "#!/bin/sh\n"
        "input=$(cat)\n"
        "printf 'EXTERNAL\\n%s\\n' \"$input\"\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    html = '<p>Hello <a href="https://example.com/1">world</a></p>'
    rendered = render_html(html, html_renderer=str(script))
    assert rendered.renderer == "external"
    assert rendered.warning == ""
    assert rendered.links == ("https://example.com/1",)
    assert rendered.text.startswith("EXTERNAL\n")
    assert html in rendered.text
    # Trailing newlines from the external command are trimmed.
    assert not rendered.text.endswith("\n")


def test_external_renderer_nonzero_falls_back_with_warning() -> None:
    rendered = render_html(
        "<p>Fallback <a href='https://example.com/x'>text</a></p>",
        html_renderer="echo boom >&2; exit 3",
    )
    assert rendered.renderer == "builtin"
    assert "exit status 3" in rendered.warning
    assert "boom" in rendered.warning
    assert "built-in" in rendered.warning
    assert rendered.text.startswith("Fallback text [1]")
    assert rendered.links == ("https://example.com/x",)


def test_external_renderer_timeout_and_errors_fall_back() -> None:
    def timeout_runner(argv: Any, **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout", 1))

    rendered = render_html(
        "<p>Timeout test</p>",
        html_renderer="slow-command",
        timeout=0.5,
        runner=timeout_runner,
    )
    assert rendered.renderer == "builtin"
    assert "timed out" in rendered.warning
    assert rendered.text == "Timeout test"

    def error_runner(argv: Any, **kwargs: Any) -> Any:
        raise OSError("cannot execute")

    rendered = render_html(
        "<p>Error test</p>",
        html_renderer="missing-command",
        runner=error_runner,
    )
    assert rendered.renderer == "builtin"
    assert "cannot execute" in rendered.warning
    assert rendered.text == "Error test"


def test_run_external_renderer_passes_html_on_stdin_and_raises_on_failure(
    tmp_path: Path,
) -> None:
    script = tmp_path / "upper.sh"
    script.write_text("#!/bin/sh\ntr 'a-z' 'A-Z'\n", encoding="utf-8")
    script.chmod(0o755)
    out = run_external_renderer("<p>abc</p>", str(script))
    assert out == "<P>ABC</P>"

    try:
        run_external_renderer("x", "exit 7")
    except ExternalRendererError as exc:
        assert "7" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ExternalRendererError")

    # A custom runner receives the shell argv, input HTML and timeout.
    seen: dict[str, Any] = {}

    def runner(argv: Any, **kwargs: Any) -> Any:
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(argv, 0, "ok", "")

    assert run_external_renderer("<p>x</p>", "cat", timeout=2.5, runner=runner) == "ok"
    assert seen["argv"] == ["/bin/sh", "-c", "cat"]
    assert seen["kwargs"]["input"] == "<p>x</p>"
    assert seen["kwargs"]["timeout"] == 2.5
