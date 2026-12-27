"""Exact model numbers and integer text independent of the interpreter's limit."""

from collections.abc import Mapping
from decimal import Context, Decimal, Inexact
from fractions import Fraction
from re import compile
from typing import NamedTuple, cast


def exact_number(value: int | float | Fraction) -> int | Fraction:
    """Keep a float's exact binary value as an integer or fraction."""
    if isinstance(value, float):
        return int(value) if value.is_integer() else Fraction(value)
    return value


def model_number(value: int | float | Fraction) -> int | Fraction:
    """Return the exact number that a model means: 1/10 for the float 0.1, not its binary value."""
    if isinstance(value, float):
        value = Fraction(repr(value))
    return int(value) if value.denominator == 1 else value


def decimal_integer(text: str) -> int:
    if len(text) <= 600:
        return int(text)
    digits = text.lstrip("+-")
    value = 0
    for start in range(0, len(digits), 300):
        chunk = digits[start : start + 300]
        value = value * 10 ** len(chunk) + int(chunk)
    return -value if text.startswith("-") else value


def decimal_text(value: int) -> str:
    if value.bit_length() < 1900:
        return str(value)
    number = abs(value)
    base = 10**300
    parts: list[str] = []
    while number >= base:
        number, rest = divmod(number, base)
        parts.append(f"{rest:0300d}")
    return ("-" if value < 0 else "") + str(number) + "".join(reversed(parts))


def fraction_text(value: int | Fraction, *, ratio: bool = False) -> str:
    """Write a reduced fraction as ``1/3`` or an integer as ``2``, regardless of length.

    With ``ratio``, include the denominator even for integers (``2/1``).
    """
    numerator = decimal_text(value.numerator)
    if not ratio and value.denominator == 1:
        return numerator
    return f"{numerator}/{decimal_text(value.denominator)}"


_DIGITS = r"\d(?:_?\d)*"
_RATIO = compile(rf"([+-]?{_DIGITS})\s*/\s*({_DIGITS})")
_DECIMAL = compile(rf"[+-]?(?:{_DIGITS}(?:\.(?:{_DIGITS})?)?|\.{_DIGITS})(?:[eE][+-]?{_DIGITS})?")


def read_fraction(value: str | int | float | Decimal | Fraction) -> Fraction:
    """Read exact integer, ratio or decimal text regardless of its digit count.

    Numeric inputs use the same conversion as `Fraction`, including a float's
    binary value. Use `model_number` for the decimal value of a model float.
    """
    if not isinstance(value, str) or len(value) <= 600:
        return Fraction(value)
    text = value.strip()
    if match := _RATIO.fullmatch(text):
        top, bottom = (decimal_integer(part.replace("_", "")) for part in match.groups())
        return Fraction(top, bottom)
    if _DECIMAL.fullmatch(text):
        return Fraction(Decimal(text))
    raise ValueError(f"Invalid literal for Fraction: {value!r}")


class NumberDisplay(NamedTuple):
    """Decimal text and whether it equals the original number."""

    text: str
    exact: bool

    def __str__(self) -> str:
        return self.text if self.exact else f"about {self.text}"


def number_display(value: int | Fraction) -> NumberDisplay:
    """Format up to 12 significant digits and report whether it took rounding."""
    context = Context(prec=12)
    number = context.divide(Decimal(value.numerator), Decimal(value.denominator)).normalize(context)
    form = "f" if -5 < number.adjusted() < 12 else "e"
    return NumberDisplay(f"{number:{form}}", exact=not context.flags[Inexact])


def display_number(value: int | Fraction) -> str:
    """Show up to 12 significant digits, prefixed with ``about`` if rounded."""
    return str(number_display(value))


def number_repr(value: object) -> str:
    if type(value) is int:
        return decimal_text(value)
    if isinstance(value, Mapping):
        return (
            "{"
            + ", ".join(
                f"{number_repr(key)}: {number_repr(item)}"
                for key, item in cast(Mapping[object, object], value).items()
            )
            + "}"
        )
    if isinstance(value, list):
        return "[" + ", ".join(map(number_repr, cast(list[object], value))) + "]"
    if isinstance(value, tuple):
        items = cast(tuple[object, ...], value)
        return "(" + ", ".join(map(number_repr, items)) + ("," if len(items) == 1 else "") + ")"
    return repr(value)


def number_text(value: int | float | Fraction) -> str:
    """Spell a number of a model exactly: as a decimal where it ends, else as a ratio such as `1/3`."""
    value = model_number(value)
    denominator = value.denominator
    twos = (denominator & -denominator).bit_length() - 1
    remainder = denominator >> twos
    fives = 0
    while remainder % 5 == 0:
        remainder //= 5
        fives += 1
    if remainder != 1:
        return f"{decimal_text(value.numerator)}/{decimal_text(denominator)}"
    places = max(twos, fives)
    if not places:
        return decimal_text(value.numerator)
    scaled = abs(value.numerator) * (10**places // denominator)
    digits = decimal_text(scaled).zfill(places + 1)
    sign = "-" if value < 0 else ""
    return f"{sign}{digits[:-places]}.{digits[-places:]}"


def index_order(index: str) -> tuple[int, int | str]:
    """Order written indices: decimal ones by their number, before the others by their text."""
    return (0, decimal_integer(index)) if index.isascii() and index.isdecimal() else (1, index)
