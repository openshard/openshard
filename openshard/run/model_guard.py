"""The person's ``[models]`` policy, applied to every model ``openshard run`` is about to call.

The routable pool already leaves out what the policy refuses. Scored selection,
planning and escalation do not pick from that pool, so they ask here.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

import click

from openshard.routing.model_policy import (
    ModelPolicyConfig,
    model_policy_from_config,
    policy_refusal,
    policy_summary,
)


class ModelGuard:
    def __init__(self, config: Any, provider: str) -> None:
        try:
            self.policy: ModelPolicyConfig = model_policy_from_config(config)
        except ValueError as exc:
            # Running without the restrictions would ignore what the person asked for.
            raise click.ClickException(f"Your [models] policy could not be read, so nothing was run: {exc}") from None
        self.summary: dict = policy_summary(self.policy)
        self.provider = provider
        self.detected: tuple[str, ...] = ()

    def refuses(self, model: str | None) -> str | None:
        """Why the policy refuses *model*, or None when it may be called."""
        return policy_refusal(self.policy, model, provider=self.provider, detected_providers=self.detected)

    def require(self, model: str | None) -> None:
        """Stop the run before a refused model is called."""
        if reason := self.refuses(model):
            raise click.ClickException(
                f"Your [models] policy does not allow {model} ({reason}) and no other model was found."
            )

    def plan_model(self, default: str, routed: str | None) -> str:
        """Planning has its own default model; a policy that refuses it plans with the routed one."""
        return default if self.refuses(default) is None else (routed or default)

    def escalation(self, chain: Iterable[str], *, needed: bool) -> list[str]:
        """*chain* without the refused models, saying so when an escalation was *needed*."""
        models = list(chain)
        refused = [m for m in models if self.refuses(m) is not None]
        if needed and refused:
            click.echo(f"  [verify] not escalating to {', '.join(refused)}: your [models] policy does not allow it.")
        return [m for m in models if m not in refused]
