"""Exercise the composition of records supplied from separate documents.

These fixtures supply separate statements directly so conflict tests can name
both sources and test the composer without first building a valid base model.
Public library reads and candidate documents are covered by the public case tests.
"""

from collections.abc import Iterable, Mapping
from os import PathLike
from typing import TypeVar

from netlab_model import Model
from netlab_model._model import _build, _read_documents  # pyright: ignore[reportPrivateUsage]

Key = TypeVar("Key")


def compose_records(*documents: Mapping[Key, object]) -> Model:
    return _build(documents)


def compose_files(paths: Iterable[str | PathLike[str]]) -> Model:
    return _read_documents(paths)
