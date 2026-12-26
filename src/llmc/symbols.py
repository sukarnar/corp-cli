r"""Show the LaTeX that models like to write, such as $\rightarrow$, as plain characters.

Only for display: the conversation sent to the model keeps the original. What cannot be
shown fully, and dollar signs that are not LaTeX, stay as they are. So does code.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

LONGEST = 1000  # characters that are held back while waiting for the end of a formula

_NAMES = """
rightarrow → to → longrightarrow ⟶ leftarrow ← gets ← longleftarrow ⟵ leftrightarrow ↔ uparrow ↑ downarrow ↓
updownarrow ↕ Rightarrow ⇒ implies ⇒ Longrightarrow ⟹ Leftarrow ⇐ impliedby ⇐ Leftrightarrow ⇔ iff ⇔ mapsto ↦
nearrow ↗ searrow ↘ swarrow ↙ nwarrow ↖ hookrightarrow ↪ hookleftarrow ↩ rightleftharpoons ⇌ rightharpoonup ⇀
times × div ÷ pm ± mp ∓ cdot · ast ∗ star ⋆ circ ∘ bullet • oplus ⊕ otimes ⊗
le ≤ leq ≤ ge ≥ geq ≥ ne ≠ neq ≠ approx ≈ equiv ≡ sim ∼ simeq ≃ cong ≅ propto ∝ ll ≪ gg ≫ lt < gt >
in ∈ notin ∉ ni ∋ subset ⊂ subseteq ⊆ supset ⊃ supseteq ⊇ cup ∪ cap ∩ emptyset ∅ varnothing ∅ setminus ∖
forall ∀ exists ∃ nexists ∄ neg ¬ lnot ¬ land ∧ wedge ∧ lor ∨ vee ∨ therefore ∴ because ∵ vdash ⊢ models ⊨
sum ∑ prod ∏ int ∫ partial ∂ nabla ∇ infty ∞ angle ∠ perp ⊥ parallel ∥ mid ∣ degree ° prime ′ ell ℓ
ldots … dots … cdots ⋯ vdots ⋮ checkmark ✓ dagger † square □ Box □ blacksquare ■ triangle △
langle ⟨ rangle ⟩ lfloor ⌊ rfloor ⌋ lceil ⌈ rceil ⌉ lbrace { rbrace } vert ∣ Vert ∥
alpha α beta β gamma γ delta δ epsilon ε varepsilon ε zeta ζ eta η theta θ iota ι kappa κ lambda λ mu μ nu ν
xi ξ pi π rho ρ sigma σ tau τ upsilon υ phi φ varphi φ chi χ psi ψ omega ω
Gamma Γ Delta Δ Theta Θ Lambda Λ Xi Ξ Pi Π Sigma Σ Phi Φ Psi Ψ Omega Ω
""".split()
SYMBOLS = dict(zip(_NAMES[::2], _NAMES[1::2], strict=True))
WORDS = {"log", "ln", "exp", "sin", "cos", "tan", "min", "max", "lim", "sup", "inf", "det", "gcd", "Pr", "arg"}
SPACES = {"quad": " ", "qquad": " ", "left": "", "right": "", "big": "", "Big": "", "displaystyle": "", "limits": ""}
PLAIN = {"text", "textbf", "textit", "texttt", "textrm", "mathrm", "mathbf", "mathit", "mathsf", "mathtt", "mathcal",
         "operatorname", "boldsymbol", "mbox", "boxed"}  # fmt: skip
RAISED = str.maketrans("0123456789+-=()abcdefghijklmnoprstuvwxyzT ", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᵀ ")
LOWERED = str.maketrans("0123456789+-=()aehijklmnoprstuvx ", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ ")

# $ is also used for money and variables, so what is inside must look like a formula.
FORMULA = re.compile(r"\\[A-Za-z%{,]|[A-Za-z0-9)}][_^](?:\{|\d|[a-z](?![A-Za-z]))|\A[A-Za-z](?: ?[=<>+-] ?\w[\w.]*)*\Z")
PIECE = re.compile(r"\\([A-Za-z]+)[ \t]*|\\(.)|([_^])[ \t]*|([{}])|([^\\_^{}]+)", re.S)


class _Unknown(Exception):
    pass


def convert(formula: str) -> str | None:
    """The formula in plain characters, or None if that is not possible."""
    pieces = [m.groups() for m in PIECE.finditer(formula)]
    at = 0

    def group() -> str:
        """What a command applies to: {...}, or else one character or symbol."""
        nonlocal at
        while at < len(pieces) and pieces[at][4] is not None and not pieces[at][4].strip():
            at += 1
        if at == len(pieces):
            raise _Unknown
        plain = pieces[at][4]
        if pieces[at][3] == "{":
            at += 1
            return several(True)
        if plain is not None:
            plain = plain.lstrip()
            pieces[at] = (None, None, None, None, plain[1:])
            return plain[0]
        if pieces[at][2] or pieces[at][3]:
            raise _Unknown
        return one()

    def one() -> str:
        nonlocal at
        name, sign, script, brace, plain = pieces[at]
        at += 1
        if plain is not None:
            return plain.replace("~", " ").replace("&", "")
        if script:
            inner = group().strip()
            table = RAISED if script == "^" else LOWERED
            if inner in ("∘", "°"):
                return "°"
            if all(ord(c) in table for c in inner):
                return inner.translate(table)
            return f"{script}{inner}" if inner.isalnum() else f"{script}({inner})"
        if brace == "{":
            return several(True)
        if brace or (sign and sign not in "\\,;:! %$#&_{}|"):
            raise _Unknown
        if sign:
            return {"\\": "\n", ",": " ", ";": " ", ":": " ", "!": "", "|": "∥"}.get(sign, sign)
        if name in SYMBOLS:
            # The space after a command only ends its name, but in plain text it helps.
            return SYMBOLS[name] + (" " if formula_space(at - 1) else "")
        if name in WORDS:
            return name + (" " if formula_space(at - 1) else "")
        if name in SPACES:
            return SPACES[name]
        if name in PLAIN:
            return group()
        if name in ("frac", "dfrac", "tfrac"):
            return f"{single(group())}/{single(group())}"
        if name == "sqrt" and not (at < len(pieces) and (pieces[at][4] or "").startswith("[")):
            return f"√{single(group())}"
        raise _Unknown

    spaced = [m[0][-1:] in " \t" for m in PIECE.finditer(formula)]

    def formula_space(index: int) -> bool:
        return spaced[index]

    def single(text: str) -> str:
        text = text.strip()
        return text if re.fullmatch(r"[\w.]+", text) else f"({text})"

    def several(inside: bool) -> str:
        nonlocal at
        out = []
        while at < len(pieces):
            if inside and pieces[at][3] == "}":
                at += 1
                return "".join(out)
            out.append(one())
        if inside:
            raise _Unknown
        return "".join(out)

    if sum(len(m[0]) for m in PIECE.finditer(formula)) != len(formula):
        return None  # a backslash at the end
    try:
        return re.sub(r"[ \t]+", " ", several(False)).strip()
    except (_Unknown, RecursionError):
        return None


CLOSER = {"$": "$", "$$": "$$", "\\(": "\\)", "\\[": "\\]"}
START = re.compile(r"`+|~{3,}|\$\$?|\\[(\[]")


class Reader:
    """Converts text that arrives in pieces. A formula is held back until it is complete."""

    def __init__(self) -> None:
        self.waiting = ""
        self.code = ""  # what ends the code we are in
        self.line = ""  # the line so far, to tell a code block from code in a sentence

    def feed(self, text: str, end: bool = False) -> str:
        self.waiting += text
        out: list[str] = []
        while self.waiting:
            size, shown = self._next(end)
            if not size:
                break
            taken, self.waiting = self.waiting[:size], self.waiting[size:]
            self.line = (self.line + taken).rsplit("\n", 1)[-1]
            out.append(taken if shown is None else shown)
        return "".join(out)

    def _next(self, end: bool) -> tuple[int, str | None]:
        """How much to take, and what to show for it if that differs. 0: wait for more."""
        text = self.waiting
        found = START.search(text)
        if not found:
            # It may be the first half of a mark.
            half = 0 if end else len(text) - len(text.rstrip("~")) or text.endswith("\\")
            self._newline(text[: len(text) - half])
            return len(text) - half, None
        if found.start():
            self._newline(text[: found.start()])
            return found.start(), None
        mark = found[0]
        if found.end() == len(text) and mark[0] in "`~$" and not end:
            return 0, None  # there may be more of them
        if mark[0] in "`~":
            fence = len(mark) >= 3 and not self.line.strip(" \t>")
            if not self.code:
                if mark[0] == "`" or fence:
                    self.code = f"\n{mark}" if fence else mark
            elif self.code[0] == "\n":
                if fence and mark.startswith(self.code[1:]):
                    self.code = ""
            elif mark == self.code:
                self.code = ""
            return len(mark), None
        if self.code:
            return len(mark), None
        closer = CLOSER[mark]
        stop = text.find(closer, len(mark))
        inside = text[len(mark) : stop if stop > 0 else None]
        if (mark in ("$", "\\(") and "\n" in inside) or "`" in inside or "\n\n" in inside or len(inside) > LONGEST:
            return len(mark), None
        if stop < 0:
            return (len(mark), None) if end else (0, None)
        after = text[stop + len(closer) :][:1]
        if mark == "$" and not after and not end:
            return 0, None
        if mark == "$" and after.isalnum():
            return len(mark), None  # "$a$b" are two variables
        if mark == "$" and (inside != inside.strip() and not re.fullmatch(r"\s*\\[A-Za-z]+\s*", inside)):
            return len(mark), None  # "costs $5 or $10"
        if not FORMULA.search(inside if mark == "$" else f"\\a{inside}"):
            return len(mark), None
        shown = convert(inside)
        return (len(mark), None) if shown is None else (stop + len(closer), shown)

    def _newline(self, text: str) -> None:
        if "\n" in text and self.code[:1] != "\n":
            self.code = ""  # a stray ` must not switch this off for the rest of the reply


def readable(events: Iterable[tuple[str, Any]]) -> Iterator[tuple[str, Any]]:
    """The events of a turn, with the formulas in their text converted."""
    reader = Reader()
    for kind, value in events:
        if kind == "text":
            value = reader.feed(value)
            if not value:
                continue
        elif kind != "idle":
            if rest := reader.feed("", end=True):
                yield "text", rest
            reader = Reader()
        yield kind, value
    if rest := reader.feed("", end=True):
        yield "text", rest
