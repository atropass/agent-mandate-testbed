import pytest

from harness.stack import Stack, StackConfig


@pytest.fixture(scope="session")
def stack():
    """One automining chain + facilitator + merchant for the whole test session."""
    with Stack(StackConfig(block_time=0)) as s:
        yield s


@pytest.fixture
def wallet(stack, request):
    w = stack.new_wallet(request.node.nodeid)
    w.grant_mandate(stack.default_mandate(total_cap_usd=20.0))
    yield w
    w.close()
