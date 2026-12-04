"""The native API advertises and runs stop_transition for lights."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable
import struct

from aioesphomeapi import EntityState, LightInfo, LightState, api_pb2
import pytest

from .raw_api_client import (
    MESSAGE_TYPE_OF,
    WIRE_FIXED32,
    WIRE_VARINT,
    RawApiClient,
    decode_fields,
    tag,
)
from .state_utils import require_entity, subscribe_after_initial_states
from .types import APIClientConnectedFactory, RunCompiledFunction

LIGHT_COMMAND = MESSAGE_TYPE_OF[api_pb2.LightCommandRequest]
LIST_LIGHT = MESSAGE_TYPE_OF[api_pb2.ListEntitiesLightResponse]
LIST_DONE = MESSAGE_TYPE_OF[api_pb2.ListEntitiesDoneResponse]
# The installed client library does not know these fields yet
FIELD_ENTITY_KEY, FIELD_SUPPORTS_STOP_TRANSITION = 2, 17
FIELD_KEY, FIELD_HAS_STATE, FIELD_STATE, FIELD_STOP_TRANSITION = 1, 2, 3, 29


@pytest.mark.asyncio
async def test_api_light_stop_transition(
    yaml_config: str,
    run_compiled: RunCompiledFunction,
    api_client_connected: APIClientConnectedFactory,
    unused_tcp_port: int,
) -> None:
    async with (
        run_compiled(yaml_config),
        api_client_connected() as client,
        RawApiClient(unused_tcp_port) as raw,
    ):
        entities, _ = await client.list_entities_services()
        fade = require_entity(entities, "fade_light", LightInfo, exact=True)
        switch = require_entity(entities, "switch_light", LightInfo, exact=True)

        states: list[LightState] = []

        def on_state(state: EntityState) -> None:
            if isinstance(state, LightState) and state.key == fade.key:
                states.append(state)

        sub = await subscribe_after_initial_states(client, entities, on_state=on_state)

        # Capability discovery: only the light that can fade advertises the stop
        await raw.connect()
        await raw.send_message(api_pb2.ListEntitiesRequest())
        await raw.read_until_frame(LIST_DONE)
        supports = {}
        for payload in raw.frames(LIST_LIGHT):
            fields = decode_fields(payload)
            key = fields[FIELD_ENTITY_KEY][0]
            supports[key] = bool(fields.get(FIELD_SUPPORTS_STOP_TRANSITION, [0])[0])
        assert supports == {fade.key: True, switch.key: False}

        def light_state(**kwargs: object) -> Awaitable[LightState]:
            next_state = sub.waiter.next_state(fade.key, LightState)
            client.light_command(key=fade.key, **kwargs)
            return next_state

        await light_state(state=True, brightness=0.1, transition_length=0)
        await light_state(brightness=1.0, transition_length=2.0)
        await asyncio.sleep(1.0)

        # The stop wins over the other fields: the turn off in the same request is not applied
        stop = (
            tag(FIELD_KEY, WIRE_FIXED32)
            + struct.pack("<I", fade.key)
            + tag(FIELD_HAS_STATE, WIRE_VARINT)
            + b"\x01"
            + tag(FIELD_STATE, WIRE_VARINT)
            + b"\x00"
            + tag(FIELD_STOP_TRANSITION, WIRE_VARINT)
            + b"\x01"
        )
        stopped_state = sub.waiter.next_state(fade.key, LightState)
        await raw.send_raw(LIGHT_COMMAND, stop)
        stopped = await stopped_state
        assert stopped.state is True
        assert 0.1 < stopped.brightness < 1.0

        # Past the end of the stopped fade, and with nothing left to stop, nothing more is published
        before = len(states)
        await raw.send_raw(LIGHT_COMMAND, stop)
        await asyncio.sleep(1.5)
        assert states[before:] == []
