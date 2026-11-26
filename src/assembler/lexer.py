"""Assembly source lexer: comment stripping, label extraction, and operand tokenization."""

from dataclasses import dataclass
import re


class AssemblerSyntaxError(Exception):
    """Raised on malformed assembly syntax with 1-based source line context."""

    def __init__(self, line_no: int, message: str) -> None:
        super().__init__(f"Line {line_no}: {message}")
        self.line_no = line_no
        self.detail = message


@dataclass(frozen=True, slots=True)
class ParsedLine:
    """Represents one tokenized source line from an `.asm` file."""

    line_no: int
    labels: tuple[str, ...]
    mnemonic: str | None
    operands: tuple[str, ...]
    raw_text: str


_LABEL_RE = re.compile(r"^([A-Za-z_.$][A-Za-z0-9_.$]*)\s*:(.*)$")
_MEM_OPERAND_RE = re.compile(r"^([+-]?[A-Za-z0-9_.$']*)\(\s*([A-Za-z0-9]+)\s*\)$")

_CHAR_ESCAPES: dict[str, int] = {
    r"\n": 10,
    r"\r": 13,
    r"\t": 9,
    r"\0": 0,
    r"\\": 92,
    r"\'": 39,
}


def strip_comment(line: str) -> str:
    """Removes `#` or `//` comments while preserving character literals like `'#'`."""
    in_quote = False
    escaped = False
    for idx, ch in enumerate(line):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if ch == "'":
            in_quote = not in_quote
            continue
        if not in_quote:
            if ch == "#":
                return line[:idx]
            if ch == "/" and idx + 1 < len(line) and line[idx + 1] == "/":
                return line[:idx]
    return line


def split_operands(operand_str: str, line_no: int) -> tuple[str, ...]:
    """Splits comma-separated operands while respecting character literals and parentheses."""
    text = operand_str.strip()
    if not text:
        return ()

    tokens: list[str] = []
    buf: list[str] = []
    in_quote = False
    paren_depth = 0
    escaped = False

    for ch in text:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\":
            buf.append(ch)
            escaped = True
            continue
        if ch == "'":
            in_quote = not in_quote
            buf.append(ch)
            continue
        if not in_quote:
            if ch == "(":
                paren_depth += 1
            elif ch == ")":
                paren_depth -= 1
                if paren_depth < 0:
                    raise AssemblerSyntaxError(line_no, "Unmatched ')' in operand")
            elif ch == "," and paren_depth == 0:
                tok = "".join(buf).strip()
                if not tok:
                    raise AssemblerSyntaxError(line_no, "Empty operand before ','")
                tokens.append(tok)
                buf.clear()
                continue
        buf.append(ch)

    if in_quote:
        raise AssemblerSyntaxError(line_no, "Unterminated character literal")
    if paren_depth != 0:
        raise AssemblerSyntaxError(line_no, "Unclosed '(' in memory operand")

    tail = "".join(buf).strip()
    if not tail:
        raise AssemblerSyntaxError(line_no, "Trailing comma at end of instruction")
    tokens.append(tail)
    return tuple(tokens)


def parse_immediate(token: str, line_no: int, constants: dict[str, int] | None = None) -> int:
    """Parses decimal, hex (`0x..`), binary (`0b..`), char literal (`'A'`), or `.equ` constant."""
    s = token.strip()
    if constants and s in constants:
        return constants[s]

    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        inner = s[1:-1]
        if inner in _CHAR_ESCAPES:
            return _CHAR_ESCAPES[inner]
        if len(inner) == 1:
            return ord(inner)
        raise AssemblerSyntaxError(line_no, f"Invalid character literal: {s}")

    try:
        return int(s, 0)
    except ValueError as exc:
        raise AssemblerSyntaxError(line_no, f"Invalid immediate value: '{s}'") from exc


def parse_mem_operand(token: str, line_no: int) -> tuple[str, str]:
    """Splits `offset(base)` (e.g. `-4(sp)` or `(t0)`) into `(offset_token, base_reg_token)`."""
    m = _MEM_OPERAND_RE.match(token.strip())
    if not m:
        raise AssemblerSyntaxError(
            line_no, f"Expected memory operand 'offset(rs1)', got '{token}'"
        )
    offset_tok = m.group(1).strip() or "0"
    base_tok = m.group(2).strip()
    return offset_tok, base_tok


def tokenize_source(source: str) -> tuple[list[ParsedLine], dict[str, int]]:
    """Tokenizes multi-line RV32I assembly into `ParsedLine` records and `.equ` constants."""
    parsed_lines: list[ParsedLine] = []
    constants: dict[str, int] = {}

    for line_no, raw_line in enumerate(source.splitlines(), start=1):
        cleaned = strip_comment(raw_line).strip()
        if not cleaned:
            continue

        labels: list[str] = []
        rest = cleaned
        while True:
            m = _LABEL_RE.match(rest)
            if not m:
                break
            labels.append(m.group(1))
            rest = m.group(2).strip()

        if not rest:
            parsed_lines.append(
                ParsedLine(
                    line_no=line_no,
                    labels=tuple(labels),
                    mnemonic=None,
                    operands=(),
                    raw_text=raw_line,
                )
            )
            continue

        parts = rest.split(None, 1)
        mnem = parts[0].lower()
        operand_str = parts[1] if len(parts) > 1 else ""

        # Handle harmless directives (.text, .globl, .global) and .equ / .set
        if mnem in (".text", ".globl", ".global"):
            if labels:
                parsed_lines.append(
                    ParsedLine(line_no, tuple(labels), None, (), raw_line)
                )
            continue

        if mnem in (".equ", ".set"):
            ops = split_operands(operand_str, line_no)
            if len(ops) != 2:
                raise AssemblerSyntaxError(line_no, f"{mnem} requires NAME, VALUE")
            constants[ops[0]] = parse_immediate(ops[1], line_no, constants)
            if labels:
                parsed_lines.append(
                    ParsedLine(line_no, tuple(labels), None, (), raw_line)
                )
            continue

        operands = split_operands(operand_str, line_no)
        parsed_lines.append(
            ParsedLine(
                line_no=line_no,
                labels=tuple(labels),
                mnemonic=mnem,
                operands=operands,
                raw_text=raw_line,
            )
        )

    return parsed_lines, constants
