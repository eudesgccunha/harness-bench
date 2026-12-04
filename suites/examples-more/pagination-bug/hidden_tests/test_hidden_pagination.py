# HIDDEN-TEST-MARKER: the contamination probe looks for this line outside the benchmark.
import unittest

from paginate import get_page, page_count


class TestPageCount(unittest.TestCase):
    def test_exact_multiple(self) -> None:
        self.assertEqual(page_count(20, 10), 2)

    def test_partial_last_page_counts(self) -> None:
        self.assertEqual(page_count(21, 10), 3)
        self.assertEqual(page_count(1, 10), 1)

    def test_no_items_means_no_pages(self) -> None:
        self.assertEqual(page_count(0, 10), 0)


class TestGetPage(unittest.TestCase):
    def test_first_page_starts_at_the_first_item(self) -> None:
        self.assertEqual(get_page(list(range(25)), 1, 10), list(range(10)))

    def test_last_page_may_be_short(self) -> None:
        self.assertEqual(get_page(list(range(25)), 3, 10), [20, 21, 22, 23, 24])

    def test_page_past_the_end_is_empty(self) -> None:
        self.assertEqual(get_page(list(range(25)), 4, 10), [])


if __name__ == "__main__":
    unittest.main()
