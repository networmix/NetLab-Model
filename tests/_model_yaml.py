"""Write YAML fixtures without turning Python object sharing into model syntax."""

from __future__ import annotations

import yaml


class _ModelDumper(yaml.SafeDumper):
    def ignore_aliases(self, data: object) -> bool:
        return True


def model_yaml(document: object, *, sort_keys: bool = True) -> str:
    return yaml.dump(document, Dumper=_ModelDumper, sort_keys=sort_keys)
