"""Safety tests for the isolated R1 real-target adapters."""

import importlib.util
from pathlib import Path
import tempfile
import unittest


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
R1_ROOT = (
    REPOSITORY_ROOT / "spikes" / "snakemake_vertical_slice" / "r1"
)


def load(name: str):
    path = R1_ROOT / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VALIDATE = load("validate_inputs")


class SnakemakeRealTargetTest(unittest.TestCase):
    def test_path_guard_accepts_only_isolated_descendants(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            tempfile.TemporaryDirectory() as other,
        ):
            root = Path(directory).resolve()
            inside = root / "video.mp4"
            inside.write_bytes(b"copied fixture")
            outside = Path(other).resolve() / "production.mp4"
            outside.write_bytes(b"production")

            self.assertEqual(
                VALIDATE.canonical_inside(
                    inside, root, require_file=True
                ),
                inside,
            )
            with self.assertRaisesRegex(ValueError, "outside isolated"):
                VALIDATE.canonical_inside(
                    outside, root, require_file=True
                )

    def test_firebird_config_uses_only_isolated_inputs_and_outputs(self) -> None:
        import json

        config = json.loads(
            (R1_ROOT / "firebird_config.json").read_text(encoding="utf-8")
        )
        allowed = Path(config["allowed_test_root"])
        for key in ("video", "toml", "work_directory"):
            self.assertTrue(Path(config[key]).is_relative_to(allowed))
        self.assertGreater(config["analysis_start_frame"], 0)


if __name__ == "__main__":
    unittest.main()
