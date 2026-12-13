# backend/peldrun/memory/policies/tests/__init__.py
"""Test package for ``peldrun.memory.policies``.

Marks the directory as a package so ``pytest`` can resolve
imports without relying on ``rootdir``-relative path magic. The
``__init__.py`` also ensures that a future test that needs a
fixture from a sibling module resolves correctly.
"""