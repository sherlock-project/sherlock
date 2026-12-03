from sherlock_project.notify import QueryNotify
from sherlock_project.sherlock import sherlock


def test_empty_site_data_returns_empty_results():
    """An empty manifest must not crash on ThreadPoolExecutor(max_workers=0)."""
    results = sherlock("testuser", {}, QueryNotify())
    assert results == {}
