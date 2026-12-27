"""CLI evidence round trips and output reservation."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from authmatrix.cli import main


class EvidenceIOTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.matrix = self.root / "matrix.json"
        source = Path(__file__).parent / "fixtures/contracts/matrix-status.json"
        self.matrix.write_bytes(source.read_bytes())
        self.output = self.root / "report.json"
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def execute(self):
        return main(["run", str(self.matrix), "--authorized", "--output", str(self.output)])

    def test_missing_directory_prevents_dispatch(self):
        self.output = self.root / "missing" / "report.json"
        with patch("authmatrix.core.deadlines.HTTPConnection") as connection:
            self.assertEqual(self.execute(), 2)
            connection.assert_not_called()

    def test_invalid_configuration_releases_output_for_retry(self):
        with patch("authmatrix.cli.run", side_effect=ValueError):
            self.assertEqual(self.execute(), 2)
        self.assertFalse(self.output.exists())

    def test_competing_writer_cannot_claim_output_during_run(self):
        def check_reservation(*args, **kwargs):
            with self.assertRaises(FileExistsError):
                self.output.touch(exist_ok=False)
            raise ValueError

        with patch("authmatrix.cli.run", side_effect=check_reservation):
            self.assertEqual(self.execute(), 2)
        self.assertFalse(self.output.exists())

    def test_large_report_round_trip_and_input_limits(self):
        matrix = json.loads(self.matrix.read_bytes())
        matrix["cases"] = [
            dict(matrix["cases"][0], id=f"case-{i}", expect_status=list(range(100, 500)))
            for i in range(200)]
        self.matrix.write_text(json.dumps(matrix), encoding="utf-8")
        args = ["--matrix", str(self.matrix)]
        xml = self.root / "report.xml"
        with patch("authmatrix.core.deadlines.HTTPConnection") as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 503
            self.assertEqual(self.execute(), 1)
            before = self.output
            self.output = self.root / "after.json"
            response.status = 200
            self.assertEqual(self.execute(), 0)
        self.assertGreater(before.stat().st_size, 1_000_000)
        self.assertEqual(main(["compare", str(before), str(self.output), *args]), 0)
        self.assertEqual(main(["junit", str(before), *args, "--output", str(xml)]), 1)
        self.assertTrue(xml.exists())
        before.write_bytes(before.read_bytes() + b" " * 3_000_000)
        self.assertEqual(main(["compare", str(before), str(self.output), *args]), 2)
        self.matrix.write_bytes(self.matrix.read_bytes() + b" " * 1_000_000)
        self.assertEqual(main(["validate", str(self.matrix)]), 2)
