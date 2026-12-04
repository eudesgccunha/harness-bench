"""Split a list into pages."""


def page_count(total: int, size: int) -> int:
    """Return how many pages hold `total` items at `size` items per page."""
    return -(-total // size)


def get_page(items: list[int], page: int, size: int) -> list[int]:
    """Return the items of page `page`. Pages start at 1."""
    start = (page - 1) * size
    return items[start : start + size]
