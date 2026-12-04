"""Tests for the code generated for light.stop_transition."""

from collections.abc import Callable
from pathlib import Path

import pytest


@pytest.mark.parametrize("action_id", ["applyaction_id", "applyaction_id_2"])
def test_stop_transition_calls_the_light(
    generate_main: Callable[[str | Path], str],
    component_config_path: Callable[[str], Path],
    action_id: str,
) -> None:
    """Both forms are one inline call on the light, with no action class."""
    main_cpp = generate_main(component_config_path("stop_transition_actions.yaml"))
    assert (
        f"static void esphome__{action_id}__fn() {{\n"
        "  ::fade_light->stop_transition();\n"
        "}\n"
    ) in main_cpp
