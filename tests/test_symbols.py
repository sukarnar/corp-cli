"""LaTeX in replies, shown as plain characters."""

import pytest
from test_gui import Page, start  # noqa: F401
from test_llmc import isolated, pki, serve  # noqa: F401 (fixtures)
from test_tools import work  # noqa: F401

from llmc.symbols import Reader, readable


def show(text, size=None):
    reader = Reader()
    pieces = [text[i : i + size] for i in range(0, len(text), size)] if size else [text]
    return "".join(reader.feed(p) for p in pieces) + reader.feed("", end=True)


CASES = [
    (r"A $\rightarrow$ B", "A → B"),
    (r"A $ \rightarrow $ B", "A → B"),
    (r"**Order** $\to$ *Item* \(\Rightarrow\) x", "**Order** → *Item* ⇒ x"),
    (r"$A \rightarrow B$, $x \le 5$ and $n = 5$", "A → B, x ≤ 5 and n = 5"),
    (r"$\text{Order ID} \rightarrow \text{Item}$", "Order ID → Item"),
    (r"$x^2 + y_1 = 10^{-3}$, $x^{a+B}$, $90^\circ$", "x² + y₁ = 10⁻³, x^(a+B), 90°"),
    (r"$\frac{a}{b+1}$ $\sqrt{16}$ $50\%$", "a/(b+1) √16 50%"),
    ("$$\n\\sum x \\times 2\n$$", "∑ x × 2"),
    (r"\[ a \neq b \]", "a ≠ b"),
    (r"costs $5 $\rightarrow$ $10", "costs $5 → $10"),
]
SAME = [
    "It costs $5 and $10, or $5-$10.",
    r"$HOME\.llmc and $env:PATH; echo $a$b $HOME$ $1$",
    r"`$\rightarrow$` and ``x ` $\to$``",
    "```\n$\\rightarrow$ `\n$\\to$\n```",
    "~~~\n$\\to$\n~~~",
    "> ```\n> $\\to$\n> ```",
    r"$\begin{matrix} a \end{matrix}$",
    r"$\unknown x$ and $\frac{a$ and $x^$ and $\sqrt[3]{x}$",
    r"C:\[a]\(b) \d+\(x\d\) \[",
    "V$SESSION and V$SQL, SYS$USERS",
    "open $\\rightarrow",
    "end \\",
]


@pytest.mark.parametrize("size", [None, 1, 2, 3, 7])
def test_formulas_become_characters(size):
    for text, expected in CASES:
        assert show(text, size) == expected
    for text in SAME:
        assert show(text, size) == text


def test_conversion_goes_on_after_code_and_stray_marks():
    assert show("```\n$\\to$\n```\n$\\to$") == "```\n$\\to$\n```\n→"
    assert show("a ` b\n$\\to$") == "a ` b\n→"


def test_long_text_is_not_held_back():
    reader = Reader()
    assert "word" in reader.feed("$" + "word " * 400)
    assert Reader().feed("plain text") == "plain text"


def test_text_comes_before_the_next_event():
    events = [("text", "a $"), ("idle", None), ("text", "\\to$ b $5"), ("tool", 1), ("text", "$\\to")]
    assert list(readable(events)) == [
        ("text", "a "), ("idle", None), ("text", "→ b "), ("text", "$5"), ("tool", 1), ("text", "$\\to"),
    ]  # fmt: skip


def test_page_shows_symbols_and_the_model_keeps_its_text(start):  # noqa: F811
    page = start(r"A $\rightarrow$ B", "ok")
    shown = "".join(e["text"] for e in page.chat(text="hi") if e["type"] == "text")
    assert shown == "A → B"
    page.chat(text="again")
    assert page.llm.seen[1]["messages"][1]["content"] == r"A $\rightarrow$ B"
