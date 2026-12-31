import pytest

from release_dispatch import ReleaseError


def refuses(operation, message):
    with pytest.raises(ReleaseError) as raised:
        operation()
    assert message in str(raised.value)
    return str(raised.value)
