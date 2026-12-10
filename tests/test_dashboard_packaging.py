import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path


class DashboardPackagingTests(unittest.TestCase):
    def test_wheel_contains_branding_images(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as temp_dir:
            build_root = Path(temp_dir)
            shutil.copy(root / "pyproject.toml", build_root)
            shutil.copytree(
                root / "src", build_root / "src",
                ignore=shutil.ignore_patterns("__pycache__", "*.egg-info"),
            )
            subprocess.run(
                [
                    sys.executable, "-m", "pip", "wheel", "--no-deps",
                    "--wheel-dir", str(build_root), str(build_root),
                ],
                check=True,
            )
            wheel = next(build_root.glob("metos_dss-*.whl"))
            with zipfile.ZipFile(wheel) as archive:
                for packaged, original in (
                    ("metos_logo.png", "metOS_Logo.png"),
                    ("gears_poster.jpeg", "Gears Poster.jpeg"),
                ):
                    self.assertEqual(
                        archive.read(f"metos/dashboard/assets/{packaged}"),
                        (root / "assets" / original).read_bytes(),
                    )


if __name__ == "__main__":
    unittest.main()
