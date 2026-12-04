"""Integration tests for the light.stop_transition action."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
import re

from aioesphomeapi import (
    APIClient,
    ButtonInfo,
    EntityInfo,
    EntityState,
    LightInfo,
    LightState,
)
import pytest

from .log_utils import LineWaiter
from .state_utils import (
    StateWaiter,
    press_and_wait,
    require_entity,
    subscribe_after_initial_states,
    wait_for_state,
)
from .types import APIClientConnectedFactory, RunCompiledFunction

PLAIN_OUT = re.compile(r"plain_out: ([\d.]+)")
INTERVAL_OUT = re.compile(r"interval_out: ([\d.]+)")

# Every fade below runs for 2 s and is stopped after 1 s, so the level reached is well inside the range
FADE_S = 2.0
STOP_AFTER_S = 1.0
# Longer than what was left of the fade, so a fade that kept running would show
SETTLE_S = 1.5


@dataclass
class Device:
    """A running fixture with its lights, its state stream and its log."""

    client: APIClient
    entities: list[EntityInfo]
    waiter: StateWaiter
    lines: LineWaiter
    states: list[tuple[float, LightState]]
    plain: LightInfo
    interval: LightInfo

    async def command(self, light: LightInfo, **kwargs: object) -> LightState:
        """Send a light command and return the state it publishes."""
        next_state = self.waiter.next_state(light.key, LightState)
        self.client.light_command(key=light.key, **kwargs)
        return await next_state

    async def press(self, button: str, light: LightInfo) -> LightState:
        """Press a button and return the state the light publishes next."""
        return await press_and_wait(
            self.client,
            self.entities,
            self.waiter,
            button,
            LightState,
            key=light.key,
        )

    def timeline_since(
        self, light: LightInfo, since: float
    ) -> list[tuple[float, LightState]]:
        return [(t, s) for t, s in self.states if s.key == light.key and t >= since]

    def states_since(self, light: LightInfo, since: float) -> list[LightState]:
        return [s for _, s in self.timeline_since(light, since)]

    def outputs_since(self, pattern: re.Pattern[str], index: int) -> list[float]:
        return [
            float(m[1])
            for line in self.lines.lines[index:]
            if (m := pattern.search(line))
        ]

    def now(self) -> float:
        return asyncio.get_running_loop().time()

    def press_only(self, button: str) -> None:
        self.client.button_command(
            require_entity(self.entities, button, ButtonInfo).key
        )


@asynccontextmanager
async def _device(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> AsyncIterator[Device]:
    lines = LineWaiter()
    states: list[tuple[float, LightState]] = []
    loop = asyncio.get_running_loop()

    def on_state(state: EntityState) -> None:
        if isinstance(state, LightState):
            states.append((loop.time(), state))

    async with (
        run_compiled(yaml_config, line_callback=lines.callback),
        api_client_connected() as client,
    ):
        entities, _ = await client.list_entities_services()
        sub = await subscribe_after_initial_states(client, entities, on_state=on_state)
        yield Device(
            client=client,
            entities=entities,
            waiter=sub.waiter,
            lines=lines,
            states=states,
            plain=require_entity(entities, "plain_light", LightInfo),
            interval=require_entity(entities, "interval_light", LightInfo),
        )


def _assert_between(state: LightState, low: float, high: float) -> None:
    assert state.state is True, state
    assert low < state.brightness < high, state


async def _assert_holds(
    device: Device, light: LightInfo, pattern: re.Pattern[str], level: float
) -> None:
    """The light publishes nothing more and its output ends at ``level``."""
    since = device.now()
    line_index = len(device.lines.lines)
    await asyncio.sleep(SETTLE_S)
    assert device.states_since(light, since) == []
    outputs = device.outputs_since(pattern, line_index)
    assert all(out == pytest.approx(level, abs=0.002) for out in outputs), outputs


@pytest.mark.asyncio
@pytest.mark.shared_yaml("light_stop_transition")
async def test_stop_keeps_the_brightness_reached(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """A fade stopped halfway stays at the level it reached, and a new fade starts from there."""
    async with _device(yaml_config, run_compiled, api_client_connected) as device:
        plain = device.plain
        await device.command(plain, state=True, brightness=0.1, transition_length=0)
        target = await device.command(plain, brightness=1.0, transition_length=FADE_S)
        assert target.brightness == pytest.approx(1.0)
        await asyncio.sleep(STOP_AFTER_S)

        line_index = len(device.lines.lines)
        stopped = await device.press("stop_plain", plain)
        _assert_between(stopped, 0.1, 1.0)
        # The output is written once more, with the level it already showed
        await asyncio.sleep(0.2)
        outputs = device.outputs_since(PLAIN_OUT, line_index)
        assert outputs, outputs
        assert outputs[-1] == pytest.approx(stopped.brightness, abs=0.002), outputs
        assert all(out <= stopped.brightness + 0.002 for out in outputs), outputs
        await _assert_holds(device, plain, PLAIN_OUT, stopped.brightness)

        # A new fade runs from the stopped level
        line_index = len(device.lines.lines)
        await device.command(plain, brightness=0.2, transition_length=0.5)
        await device.lines.wait(device.lines.expect(re.compile(r"plain_out: 0\.200")))
        outputs = device.outputs_since(PLAIN_OUT, line_index)
        assert len(outputs) >= 3, outputs
        assert outputs[0] == pytest.approx(stopped.brightness, abs=0.05), outputs
        assert any(0.25 < out < stopped.brightness - 0.05 for out in outputs), outputs


@pytest.mark.asyncio
@pytest.mark.shared_yaml("light_stop_transition")
async def test_stop_when_idle_changes_nothing(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """With nothing fading, stopping publishes nothing and writes nothing."""
    async with _device(yaml_config, run_compiled, api_client_connected) as device:
        plain = device.plain
        await device.command(plain, state=True, brightness=0.5, transition_length=0)
        await device.lines.wait_for("plain_out: 0.500")

        since = device.now()
        line_index = len(device.lines.lines)
        done = device.lines.expect("Stop Plain done")
        device.press_only("stop_plain")
        await device.lines.wait(done)
        await asyncio.sleep(0.5)

        assert device.states_since(plain, since) == []
        assert device.outputs_since(PLAIN_OUT, line_index) == []


@pytest.mark.asyncio
@pytest.mark.shared_yaml("light_stop_transition")
async def test_stopped_fade_off_stays_on(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """A fade to off that is stopped leaves the light on at the level it reached."""
    async with _device(yaml_config, run_compiled, api_client_connected) as device:
        plain = device.plain
        await device.command(plain, state=True, brightness=0.8, transition_length=0)
        target = await device.command(plain, state=False, transition_length=FADE_S)
        assert target.state is False
        await asyncio.sleep(STOP_AFTER_S)

        stopped = await device.press("stop_plain", plain)

        _assert_between(stopped, 0.0, 0.8)
        await _assert_holds(device, plain, PLAIN_OUT, stopped.brightness)


@pytest.mark.asyncio
@pytest.mark.shared_yaml("light_stop_transition")
async def test_hold_to_dim_from_off(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """The hold-to-dim recipe: a long fade up from off on press, stopped on release."""
    async with _device(yaml_config, run_compiled, api_client_connected) as device:
        plain = device.plain
        target = await device.press("hold_up_plain", plain)
        assert target.state is True
        assert target.brightness == pytest.approx(1.0)
        await asyncio.sleep(STOP_AFTER_S)

        stopped = await device.press("stop_plain", plain)

        # 1 s of the 4 s fade up from off
        _assert_between(stopped, 0.0, 0.5)
        await _assert_holds(device, plain, PLAIN_OUT, stopped.brightness)


@pytest.mark.asyncio
@pytest.mark.shared_yaml("light_stop_transition")
async def test_stop_with_publish_interval(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """A light publishing its fade on an interval reports the stop and then no more samples."""
    async with _device(yaml_config, run_compiled, api_client_connected) as device:
        light = device.interval
        await device.command(light, state=True, brightness=0.1, transition_length=0)
        started = device.now()
        await device.command(light, brightness=1.0, transition_length=FADE_S)
        await asyncio.sleep(STOP_AFTER_S)
        samples = [s.brightness for s in device.states_since(light, started)]
        assert len([b for b in samples if 0.1 < b < 1.0]) >= 3, samples

        pressed = device.now()
        device.press_only("stop_interval")
        await asyncio.sleep(SETTLE_S)

        after = device.timeline_since(light, pressed)
        # A sample already on its way may come first, then the stop, then nothing
        assert 1 <= len(after) <= 2, after
        assert all(t < pressed + 0.5 for t, _ in after), after
        stopped = after[-1][1]
        _assert_between(stopped, 0.1, 1.0)
        assert stopped.brightness >= max(samples) - 0.002, (samples, stopped)
        outputs = device.outputs_since(INTERVAL_OUT, 0)
        assert outputs[-1] == pytest.approx(stopped.brightness, abs=0.002), outputs
        await _assert_holds(device, light, INTERVAL_OUT, stopped.brightness)


@pytest.mark.asyncio
@pytest.mark.shared_yaml("light_stop_transition")
async def test_stopped_level_is_saved(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
) -> None:
    """The stopped level is saved like a call's, so it comes back after a restart."""
    async with _device(yaml_config, run_compiled, api_client_connected) as device:
        plain = device.plain
        await device.command(plain, state=True, brightness=0.1, transition_length=0)
        await device.command(plain, brightness=1.0, transition_length=FADE_S)
        await asyncio.sleep(STOP_AFTER_S)
        stopped = await device.press("stop_plain", plain)
        _assert_between(stopped, 0.1, 1.0)
        # Past the end the fade would have had, so a save of its target would have landed too
        await asyncio.sleep(SETTLE_S)

    async with run_compiled(yaml_config), api_client_connected() as client:
        entities, _ = await client.list_entities_services()
        plain = require_entity(entities, "plain_light", LightInfo)
        restored = await wait_for_state(
            client, lambda s: isinstance(s, LightState) and s.key == plain.key
        )
        assert restored.state is True
        assert restored.brightness == pytest.approx(stopped.brightness, abs=0.002)
