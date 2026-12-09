from __future__ import annotations

from typing import Callable, Coroutine, Any, Optional

import discord


class ConfirmActionView(discord.ui.View):
    """Reusable two-step confirmation view for consequential staff/admin operations."""

    def __init__(
        self,
        *,
        requester_id: int,
        confirm_label: str = "Confirm",
        cancel_label: str = "Cancel",
        confirm_style: discord.ButtonStyle = discord.ButtonStyle.danger,
        timeout: float = 45.0,
        on_confirm: Callable[[discord.Interaction], Coroutine[Any, Any, None]],
        on_cancel: Optional[Callable[[discord.Interaction], Coroutine[Any, Any, None]]] = None,
    ) -> None:
        super().__init__(timeout=timeout)
        self.requester_id = requester_id
        self._on_confirm = on_confirm
        self._on_cancel = on_cancel

        confirm_btn = discord.ui.Button(label=confirm_label, style=confirm_style, emoji="⚠️")
        confirm_btn.callback = self._handle_confirm  # type: ignore[method-assign]
        self.add_item(confirm_btn)

        cancel_btn = discord.ui.Button(label=cancel_label, style=discord.ButtonStyle.secondary)
        cancel_btn.callback = self._handle_cancel  # type: ignore[method-assign]
        self.add_item(cancel_btn)

    def disable_all(self) -> None:
        for child in self.children:
            if isinstance(child, discord.ui.Button):
                child.disabled = True

    async def _handle_confirm(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "Only the administrator who initiated this action can confirm it.",
                ephemeral=True,
            )
            return
        self.disable_all()
        await self._on_confirm(interaction)

    async def _handle_cancel(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message(
                "Only the initiating administrator can cancel.",
                ephemeral=True,
            )
            return
        self.disable_all()
        if self._on_cancel:
            await self._on_cancel(interaction)
        else:
            await interaction.response.edit_message(content="✅ Action cancelled. No changes were made.", view=self)