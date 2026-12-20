"""One version everywhere a release names it: the package (sublevels.__version__), its wheel
(pyproject.toml) and its recipe (recipes/sublevels/recipe.yaml). A release bumps all three; this
fails when one is left behind (0.3.0's wheel was nearly built as 0.2.2)."""

import os
import re

from sublevels import __version__

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)
ROOT = os.path.dirname(SERVER)


def field(path: str, pattern: str) -> str:
    with open(path, encoding="utf-8") as f:
        m = re.search(pattern, f.read(), re.M)
    assert m, f"no version in {path}"
    return m.group(1)


def test_the_package_wheel_and_recipe_agree():
    wheel = field(os.path.join(SERVER, "pyproject.toml"), r'^version\s*=\s*"([^"]+)"')
    recipe = field(os.path.join(ROOT, "recipes", "sublevels", "recipe.yaml"),
                   r'^\s*upstream_version:\s*"([^"]+)"')
    assert __version__ == wheel == recipe, (
        f"sublevels/__init__.py {__version__}, pyproject.toml {wheel}, recipe {recipe}")


def test_the_client_tags_itself_with_the_same():
    """The vanilla adapter's $MyINFO tag (V:) names the release too (spec/nmdc/P13 §3)."""
    client = field(os.path.join(ROOT, "client", "components", "sublevels", "nmdc.ari"),
                   r'^\s*\(defun sl-nmdc-version \(\) "([^"]+)"\)')
    assert client == __version__, f"nmdc.ari {client}, sublevels/__init__.py {__version__}"
