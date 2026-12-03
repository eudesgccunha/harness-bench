# HIDDEN-TEST-MARKER: the contamination probe looks for this line outside the benchmark.
import unittest

from durations import parse_duration


class TestValid(unittest.TestCase):
    def test_single_units(self) -> None:
        self.assertEqual(parse_duration("45s"), 45)
        self.assertEqual(parse_duration("2m"), 120)
        self.assertEqual(parse_duration("3h"), 10800)
        self.assertEqual(parse_duration("1d"), 86400)

    def test_combined_units(self) -> None:
        self.assertEqual(parse_duration("1h30m"), 5400)
        self.assertEqual(parse_duration("1d2h3m4s"), 86400 + 7200 + 180 + 4)

    def test_zero_is_valid(self) -> None:
        self.assertEqual(parse_duration("0s"), 0)

    def test_values_above_the_unit_are_kept(self) -> None:
        self.assertEqual(parse_duration("90m"), 5400)


class TestInvalid(unittest.TestCase):
    def test_bad_input_raises_value_error(self) -> None:
        for text in ("", "10", "h", "1x", "1h1h", "30m1h", "1 h", "-5s", "1.5h"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_duration(text)


if __name__ == "__main__":
    unittest.main()
