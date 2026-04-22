"""
setups/__init__.py
==================
Auto-discovers setup classes in this folder.

Drop a new file like `my_great_idea.py` containing a class that inherits
from `BaseSetup`, and SetupRunner will pick it up on next start.

Files starting with `_` are ignored (use `_template.py` for templates).
"""

from __future__ import annotations
import importlib
import pkgutil
from pathlib import Path
from typing import List, Type

from .base import BaseSetup

__all__ = ["discover_setups", "BaseSetup"]


def discover_setups() -> List[Type[BaseSetup]]:
    """Find every BaseSetup subclass in the package."""
    found: List[Type[BaseSetup]] = []
    pkg_path = Path(__file__).parent

    for _, mod_name, ispkg in pkgutil.iter_modules([str(pkg_path)]):
        if ispkg or mod_name.startswith("_") or mod_name == "base":
            continue
        try:
            module = importlib.import_module(f"setups.{mod_name}")
        except Exception as e:
            print(f"  ⚠ failed to load setups/{mod_name}.py: {e}")
            continue
        for attr_name in dir(module):
            attr = getattr(module, attr_name)
            if (isinstance(attr, type)
                    and issubclass(attr, BaseSetup)
                    and attr is not BaseSetup):
                found.append(attr)
    return found
