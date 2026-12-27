"""Bridge mutmut 3.8.0's statistics collector to pytest 9.2's public node IDs."""

import pytest


@pytest.hookimpl(trylast=True)
def pytest_collection_modifyitems(config, items):
    """Supply the removed private alias only to the pinned stats collector.

    Mutmut 3.8.0 reads item._nodeid at teardown. Pytest 9.2 retains the
    public item.nodeid but removed that backing attribute. The upstream
    3.8.1 fix reads nodeid directly; upgrading also changes the mutation
    generator. Preserve the currently gated population and exact test IDs.
    """
    if not any(
        type(plugin).__module__ == "mutmut.runners.harness"
        and type(plugin).__name__ == "StatsCollector"
        for plugin in config.pluginmanager.get_plugins()
    ):
        return

    for item in items:
        if not hasattr(item, "_nodeid"):
            item._nodeid = item.nodeid
