"""The version of a release is written in three places, which must agree."""

import re
import tomllib
import unittest

import fixtures
import harness_bench as hb


class VersionTest(unittest.TestCase):
    def test_engine_project_and_changelog_name_the_same_release(self) -> None:
        project = tomllib.loads((fixtures.ROOT / "pyproject.toml").read_text())["project"]["version"]
        released = re.search(r"^## (\d+\.\d+\.\d+(?:rc\d+)?) ", (fixtures.ROOT / "CHANGELOG.md").read_text(), re.M)
        assert released is not None, "CHANGELOG.md has no released version"
        self.assertEqual((hb.VERSION, project), (released[1], released[1]))


if __name__ == "__main__":
    unittest.main()
