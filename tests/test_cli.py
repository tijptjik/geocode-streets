import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime

from geocode_streets.cli import (
    parse_args,
    Point,
    load_records,
    midpoint_along_geometry,
    split_bilingual_name,
    timestamp_output_path,
)


class CliTests(unittest.TestCase):
    def test_split_bilingual_name_english_then_chinese(self) -> None:
        street = split_bilingual_name("Yin On Street 燕安街")
        self.assertEqual(street.english, "Yin On Street")
        self.assertEqual(street.chinese, "燕安街")

    def test_split_bilingual_name_english_only(self) -> None:
        street = split_bilingual_name("Queen's Road Central")
        self.assertEqual(street.english, "Queen's Road Central")
        self.assertIsNone(street.chinese)

    def test_midpoint_along_geometry_returns_point_on_line(self) -> None:
        midpoint = midpoint_along_geometry(
            [
                Point(lat=22.0, lon=114.0),
                Point(lat=22.0, lon=114.002),
                Point(lat=22.0, lon=114.004),
            ]
        )
        self.assertEqual(midpoint.lat, 22.0)
        self.assertAlmostEqual(midpoint.lon, 114.002)

    def test_load_records_from_csv_with_headers(self) -> None:
        with TemporaryDirectory() as temp_dir:
            csv_path = Path(temp_dir) / "input.csv"
            csv_path.write_text(
                "STREET_BI,STREET_OSM\nYin On Street 燕安街,燕安街 Yin On Street\n",
                encoding="utf-8",
            )
            records = load_records(csv_path)

        self.assertEqual(
            records,
            [{"STREET_BI": "Yin On Street 燕安街", "STREET_OSM": "燕安街 Yin On Street"}],
        )

    def test_load_records_rejects_non_csv(self) -> None:
        with TemporaryDirectory() as temp_dir:
            json_path = Path(temp_dir) / "input.json"
            json_path.write_text("[]", encoding="utf-8")
            with self.assertRaises(SystemExit) as context:
                load_records(json_path)

        self.assertIn("Expected .csv", str(context.exception))

    def test_parse_args_skip(self) -> None:
        args = parse_args(["--skip", "4"])
        self.assertEqual(args.skip, 4)

    def test_timestamp_output_path(self) -> None:
        output_path = timestamp_output_path(
            Path("data/geocoded.json"),
            now=datetime(2026, 3, 15, 16, 30, 45),
        )
        self.assertEqual(output_path, Path("data/geocoded-20260315-163045.json"))


if __name__ == "__main__":
    unittest.main()
