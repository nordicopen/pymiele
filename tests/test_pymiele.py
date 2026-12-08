"""Tests for MieleAPI HTTP GET retry behavior."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientConnectionError, ClientResponseError
import pytest

from pymiele import AbstractAuth, MieleAPI
from pymiele.pymiele import GET_MAX_RETRIES, GET_RETRY_BACKOFF


class _DummyAuth(AbstractAuth):
    """Minimal auth stub for testing MieleAPI."""

    def __init__(self) -> None:
        """Initialize dummy auth without a live aiohttp session."""
        super().__init__(MagicMock(), "https://api.mcs3.miele.com/v1")

    async def async_get_access_token(self) -> str:
        """Return a dummy bearer token."""
        return "test-token"


def _make_response(status: int, payload: Any = None) -> MagicMock:
    """Create a mock aiohttp ClientResponse."""
    response = MagicMock()
    response.status = status
    if status >= 400:
        response.raise_for_status.side_effect = ClientResponseError(
            request_info=MagicMock(),
            history=(),
            status=status,
            message=f"HTTP {status}",
        )
    else:
        response.raise_for_status.return_value = None
        response.json = AsyncMock(return_value=payload)
    return response


@pytest.mark.asyncio
async def test_get_devices_success_no_retry() -> None:
    """Test a healthy GET request returns immediately without sleeping."""
    auth = _DummyAuth()
    auth.request = AsyncMock(return_value=_make_response(200, {"dev1": {}}))  # type: ignore[method-assign]
    api = MieleAPI(auth)

    with patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        result = await api.get_devices()

    assert result == {"dev1": {}}
    assert auth.request.await_count == 1
    auth.request.assert_awaited_once_with(
        "GET", "/devices", headers={"Accept": "application/json"}
    )
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [500, 502, 503, 504])
async def test_get_retries_transient_5xx_and_succeeds(status: int) -> None:
    """Test transient 5xx responses are retried and recover on success."""
    auth = _DummyAuth()
    auth.request = AsyncMock(  # type: ignore[method-assign]
        side_effect=[
            _make_response(status),
            _make_response(200, {"dev1": {"ok": True}}),
        ]
    )
    api = MieleAPI(auth)

    with patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        result = await api.get_devices("dev1")

    assert result == {"dev1": {"ok": True}}
    assert auth.request.await_count == 2
    assert mock_sleep.await_count == 1
    delay = mock_sleep.await_args_list[0].args[0]
    assert GET_RETRY_BACKOFF <= delay <= GET_RETRY_BACKOFF + 0.25


@pytest.mark.asyncio
async def test_get_retries_up_to_max_then_succeeds() -> None:
    """Test recovery on the final retry attempt uses exponential backoff."""
    auth = _DummyAuth()
    responses: Sequence[MagicMock] = [
        _make_response(500),
        _make_response(503),
        _make_response(200, {"recovered": True}),
    ]
    auth.request = AsyncMock(side_effect=responses)  # type: ignore[method-assign]
    api = MieleAPI(auth)

    with patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        result = await api.get_devices()

    assert result == {"recovered": True}
    assert auth.request.await_count == GET_MAX_RETRIES + 1
    assert mock_sleep.await_count == GET_MAX_RETRIES
    first_delay = mock_sleep.await_args_list[0].args[0]
    second_delay = mock_sleep.await_args_list[1].args[0]
    assert GET_RETRY_BACKOFF <= first_delay <= GET_RETRY_BACKOFF + 0.25
    assert GET_RETRY_BACKOFF * 2 <= second_delay <= GET_RETRY_BACKOFF * 2 + 0.25


@pytest.mark.asyncio
async def test_get_raises_after_exhausting_retries() -> None:
    """Test persistent 5xx errors raise the original ClientResponseError."""
    auth = _DummyAuth()
    auth.request = AsyncMock(  # type: ignore[method-assign]
        side_effect=[_make_response(500) for _ in range(GET_MAX_RETRIES + 1)]
    )
    api = MieleAPI(auth)

    with (
        patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        pytest.raises(ClientResponseError) as exc_info,
    ):
        await api.get_devices()

    assert exc_info.value.status == 500
    assert auth.request.await_count == GET_MAX_RETRIES + 1
    assert mock_sleep.await_count == GET_MAX_RETRIES


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [400, 401, 403, 404, 429])
async def test_get_does_not_retry_non_5xx_errors(status: int) -> None:
    """Test 4xx responses fail immediately without retrying."""
    auth = _DummyAuth()
    auth.request = AsyncMock(return_value=_make_response(status))  # type: ignore[method-assign]
    api = MieleAPI(auth)

    with (
        patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        pytest.raises(ClientResponseError) as exc_info,
    ):
        await api.get_actions("dev1")

    assert exc_info.value.status == status
    assert auth.request.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("error", [TimeoutError(), ClientConnectionError("down")])
async def test_get_does_not_retry_timeout_or_connection_error(
    error: Exception,
) -> None:
    """Test timeouts and connection errors propagate immediately."""
    auth = _DummyAuth()
    auth.request = AsyncMock(side_effect=error)  # type: ignore[method-assign]
    api = MieleAPI(auth)

    with (
        patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        pytest.raises(type(error)),
    ):
        await api.get_devices()

    assert auth.request.await_count == 1
    mock_sleep.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "args", "expected_path"),
    [
        ("get_devices", (), "/devices"),
        ("get_devices", ("dev1",), "/devices/dev1"),
        ("get_actions", ("dev1",), "/devices/dev1/actions"),
        ("get_programs", ("dev1",), "/devices/dev1/programs"),
        ("get_rooms", ("dev1",), "/devices/dev1/rooms"),
        ("get_filling_levels", (), "/devices/fillingLevels"),
        ("get_filling_levels", ("dev1",), "/devices/dev1/fillingLevels"),
        ("get_failure_details", ("dev1",), "/devices/dev1/failureDetails"),
        ("get_camera", ("dev1",), "/devices/dev1/camera"),
    ],
)
async def test_all_get_endpoints_retry_500(
    method_name: str, args: tuple[str, ...], expected_path: str
) -> None:
    """Test every GET endpoint hits its expected path and retries HTTP 500."""
    auth = _DummyAuth()
    auth.request = AsyncMock(  # type: ignore[method-assign]
        side_effect=[_make_response(500), _make_response(200, {"ok": True})]
    )
    api = MieleAPI(auth)

    with patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep:
        result = await getattr(api, method_name)(*args)

    assert result == {"ok": True}
    assert auth.request.await_count == 2
    assert mock_sleep.await_count == 1
    for call in auth.request.await_args_list:
        assert call.args == ("GET", expected_path)
        assert call.kwargs == {"headers": {"Accept": "application/json"}}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method_name", "args"),
    [
        ("send_action", ("dev1", {"powerOn": True})),
        ("set_target_temperature", ("dev1", -18.0, 1)),
        ("set_program", ("dev1", {"programId": 1})),
        ("set_room", ("dev1", {"roomId": 1})),
    ],
)
async def test_put_endpoints_do_not_retry_500(
    method_name: str, args: tuple[Any, ...]
) -> None:
    """Test state-changing PUT endpoints are never silently retried."""
    auth = _DummyAuth()
    auth.request = AsyncMock(return_value=_make_response(500))  # type: ignore[method-assign]
    api = MieleAPI(auth)

    with (
        patch("pymiele.pymiele.asyncio.sleep", new_callable=AsyncMock) as mock_sleep,
        pytest.raises(ClientResponseError) as exc_info,
    ):
        await getattr(api, method_name)(*args)

    assert exc_info.value.status == 500
    assert auth.request.await_count == 1
    mock_sleep.assert_not_awaited()
