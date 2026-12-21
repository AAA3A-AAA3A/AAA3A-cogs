import asyncio
import datetime as dt
import io
import re
import typing

import discord

from AAA3A_utils import Cog, CogsUtils, Loop, Menu, Settings
from redbot.core import Config, commands, modlog
from redbot.core.bot import Red
from redbot.core.i18n import Translator, cog_i18n
from redbot.core.utils.chat_formatting import box, humanize_list, pagify

from .converters import (
    Emoji,
    ForumTagConverter,
    ModalConverter,
    MyMessageConverter,
    ProfileConverter,
)
from .dashboard_integration import DashboardIntegration
from .types import Ticket, get_non_animated_asset
from .views import (
    ClosedTicketControls,
    CreateTicketView,
    OwnerCloseConfirmation,
    TicketView,
)

# Credits:
# General repo credits.

_: Translator = Translator("Tickets", __file__)

DANK_MEMER_BOT_ID: int = 270904126974590976


class TicketConverter(commands.Converter):
    async def convert(self, ctx: commands.Context, argument: str) -> Ticket:
        cog = ctx.bot.get_cog("Tickets")
        try:
            arg = int(argument)
        except ValueError:
            ticket = None
        else:
            ticket = cog.get_ticket_from_channel(ctx.guild.id, arg) or discord.utils.get(
                cog.tickets.get(ctx.guild.id, {}).values(),
                message_id=arg,
            )
        if ticket is None:
            try:
                ticket = cog.tickets[ctx.guild.id][int(argument.removeprefix("#"))]
            except (ValueError, KeyError):
                raise commands.BadArgument(_("Ticket not found."))
        try:
            channel = await ticket.resolve_channel()
        except discord.HTTPException:
            channel = None
        if (
            channel is None or not channel.permissions_for(ctx.author).view_channel
        ) and ctx.author.id not in ctx.bot.owner_ids:
            raise commands.UserFeedbackCheckFailure(
                _("You don't have permission to view the channel of this ticket."),
            )
        return ticket


@cog_i18n(_)
class Tickets(DashboardIntegration, Cog):
    """Configure and manage a tickets system for your server!"""

    def __init__(self, bot: Red) -> None:
        super().__init__(bot=bot)

        self.config: Config = Config.get_conf(
            self,
            identifier=205192943327321000143939875896557571750,
            force_registration=True,
        )
        self.default_profile_settings: dict[str, typing.Any] = {
            "enabled": False,
            "max_open_tickets_by_member": 5,
            "creating_modal": None,
            "channel_name": None,
            "welcome_message": "Welcome {owner_mention}! 👋",
            "custom_message": "Don't ping staff members, they will answer you as soon as possible.",
            "close_reopen_reason_modal": True,
            "create_modlog_case": False,
            "transcripts": True,
            "always_include_item_label": False,
            "disable_default_open_modal": False,
            # Roles.
            "support_roles": [],
            "ping_roles": [],
            "speak_roles": [],
            "view_roles": [],
            "whitelist_roles": [],
            "blacklist_roles": [],
            "ticket_role": None,
            # Channels.
            "forum_channel": None,
            "forum_tags": [],
            "category_open": None,
            "category_closed": None,
            "auto_create_categories": False,
            "logs_channel": None,
            # Checks.
            "owner_close_confirmation": True,
            "owner_can_close": True,
            "owner_can_reopen": True,
            "owner_can_add_members": False,
            "owner_can_remove_members": False,
            "close_on_leave": True,
            "close_after_dank_payout": False,
            "auto_delete_on_close": None,
            # Emojis.
            "emojis": {
                "close": "✖️",
                "reopen": "👐",
                "claim": "👥",
                "unclaim": "👤",
                "lock": "🔒",
                "unlock": "🔓",
                "transcript": "📜",
                "delete": "🗑️",
                "approve_appeal": "🛡️",
            },
            # Appeal feature.
            "appeals": {
                "enabled": False,
                "guild_id": None,
                "invite_code": None,
            },
        }
        guild_settings = {
            "tickets": {},
            "last_id": 0,
            "profiles": {},
            "default_profile_settings": self.default_profile_settings,
            "buttons_dropdowns": {},
            "overflow_categories": {},  # Main category ID -> IDs of the categories created.
        }
        guild_settings["profiles"]["main"] = self.default_profile_settings
        self.config.register_guild(**guild_settings)
        self.config.register_member(
            tickets_number=0,
            closed_tickets_number=0,
        )

        self.tickets: dict[int, dict[int, Ticket]] = {}
        self.ids_locks: dict[int, asyncio.Lock] = {}
        self.categories_locks: dict[int, asyncio.Lock] = {}
        self.missing_profile_warnings: set[tuple[int, int]] = set()
        self.load_tickets_task: asyncio.Task | None = None

        _settings: dict[str, dict[str, typing.Any]] = {
            "enabled": {
                "converter": bool,
                "description": "Whether the profile is enabled or not.",
            },
            "creating_modal": {
                "converter": ModalConverter,
                "description": "Whether a modal will be sent to the ticket owner when they create a ticket.\n\n**Example:**\n```\n[p]settickets creatingmodal <profile>\n- label: What is the problem?\n  style: 2 #  short = 1, paragraph = 2\n  required: True\n  default: None\n  placeholder: None\n  min_length: None\n  max_length: None\n```",
                "no_slash": True,
            },
            "max_open_tickets_by_member": {
                "converter": commands.Range[int, 1, 50],
                "description": "Maximum number of open tickets a member can have.",
            },
            "channel_name": {
                "converter": commands.Range[str, 1, 500],
                "description": "Name of the channel where the tickets will be created, reduced to 100 characters. You can use the following placeholders: `{id}`, `{emoji}`, `{owner_display_name}`, `{owner_name}`, `{owner_mention}`, `{owner_id}`, `{guild_name}` and `{guild_id}`.",
                "no_slash": True,
            },
            "welcome_message": {
                "converter": commands.Range[str, 1, 1000],
                "description": "Welcome message that will be sent when a ticket is created. You can use the following placeholders: `{id}`, `{emoji}`, `{owner_display_name}`, `{owner_name}`, `{owner_mention}`, `{owner_id}`, `{guild_name}` and `{guild_id}`.",
                "no_slash": True,
            },
            "custom_message": {
                "converter": commands.Range[str, 1, 3000],
                "description": "Custom message that will be sent when a ticket is created. You can use the following placeholders: `{id}`, `{emoji}`, `{owner_display_name}`, `{owner_name}`, `{owner_mention}`, `{owner_id}`, `{guild_name}` and `{guild_id}`.",
            },
            "close_reopen_reason_modal": {
                "converter": bool,
                "description": "Whether a modal will be sent to the ticket owner when they close or reopen a ticket for asking a reason.",
                "no_slash": True,
            },
            "create_modlog_case": {
                "converter": bool,
                "description": "Whether a modlog's case will be created when a ticket is created.",
                "no_slash": True,
            },
            "transcripts": {
                "converter": bool,
                "description": "Whether a transcript will be created when a ticket is deleted.",
                "no_slash": True,
            },
            "always_include_item_label": {
                "converter": bool,
                "description": "Whether the item label will always be included in the embeds.",
                "no_slash": True,
            },
            "disable_default_open_modal": {
                "converter": bool,
                "description": "Whether the default open modal will be disabled.",
                "no_slash": True,
            },
            # Roles.
            "support_roles": {
                "converter": commands.Greedy[discord.Role],
                "description": "Roles that can support tickets.",
            },
            "ping_roles": {
                "converter": commands.Greedy[discord.Role],
                "description": "Roles that will be pinged when a ticket is created.",
            },
            "speak_roles": {
                "converter": commands.Greedy[discord.Role],
                "description": "Roles that can speak in the ticket channel.",
                "no_slash": True,
            },
            "view_roles": {
                "converter": commands.Greedy[discord.Role],
                "description": "Roles that can view tickets.",
            },
            "whitelist_roles": {
                "converter": commands.Greedy[discord.Role],
                "description": "Roles that can create tickets.",
            },
            "blacklist_roles": {
                "converter": commands.Greedy[discord.Role],
                "description": "Roles that can't create tickets.",
            },
            "ticket_role": {
                "converter": discord.Role,
                "description": "Role that will be added to the ticket owner for the duration of the ticket.",
                "no_slash": True,
            },
            # Channels.
            "forum_channel": {
                "converter": typing.Union[discord.ForumChannel, discord.TextChannel],
                "description": "Forum/text channel where the tickets will be created as threads.",
            },
            "forum_tags": {
                "converter": commands.Greedy[ForumTagConverter],
                "description": "Tags that will be added to the threads in the forum channel.",
                "no_slash": True,
            },
            "category_open": {
                "converter": discord.CategoryChannel,
                "description": "Category where the open tickets will be created.",
            },
            "category_closed": {
                "converter": discord.CategoryChannel,
                "description": "Category where the closed tickets will be created.",
            },
            "auto_create_categories": {
                "converter": bool,
                "description": "Whether a copy of the open/closed category will be created when it is full (50 channels).",
                "no_slash": True,
            },
            "logs_channel": {
                "converter": typing.Union[
                    discord.TextChannel,
                    discord.VoiceChannel,
                    discord.Thread,
                ],
                "description": "Channel where the logs will be sent.",
            },
            # Checks.
            "owner_close_confirmation": {
                "converter": bool,
                "description": "Whether the ticket owner get a message to confirm the closing of the ticket.",
                "no_slash": True,
            },
            "owner_can_close": {
                "converter": bool,
                "description": "Whether the ticket owner can close the ticket.",
                "no_slash": True,
            },
            "owner_can_reopen": {
                "converter": bool,
                "description": "Whether the ticket owner can reopen the ticket.",
                "no_slash": True,
            },
            "owner_can_add_members": {
                "converter": bool,
                "description": "Whether the ticket owner can add members to the ticket.",
                "no_slash": True,
            },
            "owner_can_remove_members": {
                "converter": bool,
                "description": "Whether the ticket owner can remove members from the ticket.",
                "no_slash": True,
            },
            "close_on_leave": {
                "converter": bool,
                "description": "Whether the ticket will be closed when the owner leaves the server.",
                "no_slash": True,
            },
            "close_after_dank_payout": {
                "converter": bool,
                "description": "Whether the ticket will be closed after a Dank Memer payout.",
                "no_slash": True,
            },
            "auto_delete_on_close": {
                "converter": commands.Range[int, 0, 30 * 24],
                "description": "Time in hours before the ticket is deleted after being closed. Set to 0 for an immediate deletion.",
                "no_slash": True,
            },
            # Emojis.
            "emoji_close": {
                "path": ["emojis", "close"],
                "converter": Emoji,
                "description": "Emoji of the `Close` buttons.",
                "no_slash": True,
            },
            "emoji_reopen": {
                "path": ["emojis", "reopen"],
                "converter": Emoji,
                "description": "Emoji of the `Reopen` buttons.",
                "no_slash": True,
            },
            "emoji_claim": {
                "path": ["emojis", "claim"],
                "converter": Emoji,
                "description": "Emoji of the `Claim` button.",
                "no_slash": True,
            },
            "emoji_unclaim": {
                "path": ["emojis", "unclaim"],
                "converter": Emoji,
                "description": "Emoji of the `Unclaim` button.",
                "no_slash": True,
            },
            "emoji_lock": {
                "path": ["emojis", "lock"],
                "converter": Emoji,
                "description": "Emoji of the `Lock` button.",
                "no_slash": True,
            },
            "emoji_unlock": {
                "path": ["emojis", "unlock"],
                "converter": Emoji,
                "description": "Emoji of the `Unlock` button.",
                "no_slash": True,
            },
            "emoji_transcript": {
                "path": ["emojis", "transcript"],
                "converter": Emoji,
                "description": "Emoji of the `Transcript` button.",
                "no_slash": True,
            },
            "emoji_delete": {
                "path": ["emojis", "delete"],
                "converter": Emoji,
                "description": "Emoji of the `Delete` button.",
                "no_slash": True,
            },
            "emoji_approve_appeal": {
                "path": ["emojis", "approve_appeal"],
                "converter": Emoji,
                "description": "Emoji of the `Approve Appeal` button.",
                "no_slash": True,
            },
        }
        self.settings: Settings = Settings(
            bot=self.bot,
            cog=self,
            config=self.config,
            group=self.config.GUILD,
            settings=_settings,
            global_path=["profiles"],
            use_profiles_system=True,
            can_edit=True,
            commands_group=self.settickets,
        )

    async def cog_load(self) -> None:
        await super().cog_load()
        await modlog.register_casetypes(
            [
                {
                    "name": "ticket_created",
                    "default_setting": True,
                    "image": "❓",
                    "case_str": "Ticket Created",
                },
                {
                    "name": "ticket_claimed",
                    "default_setting": True,
                    "image": "👥",
                    "case_str": "Ticket Claimed",
                },
                {
                    "name": "ticket_unclaimed",
                    "default_setting": True,
                    "image": "👤",
                    "case_str": "Ticket Unclaimed",
                },
                {
                    "name": "ticket_closed",
                    "default_setting": True,
                    "image": "❌",
                    "case_str": "Ticket Closed",
                },
                {
                    "name": "ticket_reopened",
                    "default_setting": True,
                    "image": "👐",
                    "case_str": "Ticket Reopened",
                },
                {
                    "name": "ticket_locked",
                    "default_setting": True,
                    "image": "🔒",
                    "case_str": "Ticket Locked",
                },
                {
                    "name": "ticket_unlocked",
                    "default_setting": True,
                    "image": "🔓",
                    "case_str": "Ticket Unlocked",
                },
                {
                    "name": "ticket_member_added",
                    "default_setting": True,
                    "image": "➕",
                    "case_str": "Member Added to Ticket",
                },
                {
                    "name": "ticket_member_removed",
                    "default_setting": True,
                    "image": "➖",
                    "case_str": "Member Removed from Ticket",
                },
                {
                    "name": "ticket_appeal_approved",
                    "default_setting": True,
                    "image": "🛡️",
                    "case_str": "Ticket Appeal Approved",
                },
                {
                    "name": "ticket_deleted",
                    "default_setting": True,
                    "image": "🗑️",
                    "case_str": "Ticket Deleted",
                },
            ],
        )
        await self.settings.add_commands()
        self.load_tickets_task = asyncio.create_task(self.load_tickets())

    async def cog_unload(self) -> None:
        if self.load_tickets_task is not None:
            self.load_tickets_task.cancel()
        await super().cog_unload()

    async def red_delete_data_for_user(self, *, requester: str, user_id: int) -> None:
        """Delete the user's tickets counters in each guild. The tickets are kept."""
        member_group = self.config._get_base_group(self.config.MEMBER)
        async with member_group.all() as members_data:
            for guild_id in list(members_data):
                members_data[guild_id].pop(str(user_id), None)
                if not members_data[guild_id]:
                    del members_data[guild_id]

    async def red_get_data_for_user(self, *, user_id: int) -> dict[str, io.BytesIO]:
        """Get the user's tickets counters in each guild."""
        data = {
            guild_id: members[user_id]
            for guild_id, members in (await self.config.all_members()).items()
            if user_id in members
        }
        if not data:
            return {}
        file = io.BytesIO(str({Config.MEMBER: data}).encode(encoding="utf-8"))
        return {f"{self.qualified_name}.json": file}

    def get_ticket_from_channel(self, guild_id: int, channel_id: int) -> Ticket | None:
        # Archived threads aren't cached, so `ticket.channel` can't be used here.
        return discord.utils.get(self.tickets.get(guild_id, {}).values(), channel_id=channel_id)

    async def get_ticket_id(self, guild: discord.Guild, wanted_id: int | None = None) -> int:
        async with self.ids_locks.setdefault(guild.id, asyncio.Lock()):
            used_ids = {
                int(ticket_id) for ticket_id in await self.config.guild(guild).tickets()
            } | set(self.tickets.get(guild.id, {}))
            last_id = await self.config.guild(guild).last_id()
            if wanted_id is not None and wanted_id not in used_ids:
                new_id = wanted_id
            else:
                new_id = last_id + 1
                while new_id in used_ids:
                    new_id += 1
            if new_id > last_id:
                await self.config.guild(guild).last_id.set(new_id)
        return new_id

    async def get_category(self, guild: discord.Guild, main_category_id: int | None, auto_create: bool, current_category: discord.CategoryChannel | None = None) -> discord.CategoryChannel | None:
        """Get the main category or one of its copies with room, and create a copy if needed.

        Args:
            guild: The guild of the ticket.
            main_category_id: The ID of the category set in the profile.
            auto_create: Whether a copy can be created when all the categories are full.
            current_category: The category of the ticket channel, kept if it belongs to the set.

        Returns:
            The category to use, or None if the main category isn't set or doesn't exist.

        Raises:
            RuntimeError: If all the categories are full and no copy can be created.
        """
        if main_category_id is None or not isinstance(
            main_category := guild.get_channel(main_category_id),
            discord.CategoryChannel,
        ):
            return None
        overflow_categories = self.config.guild(guild).overflow_categories
        async with self.categories_locks.setdefault(guild.id, asyncio.Lock()):
            categories = [main_category] + [
                category
                for category_id in await overflow_categories.get_raw(
                    str(main_category.id),
                    default=[],
                )
                if (category := guild.get_channel(category_id)) is not None
            ]
            if current_category in categories:
                return current_category
            for category in categories:
                if len(category.channels) < 50:
                    return category
            if not auto_create:
                raise RuntimeError(
                    _("The category {category.mention} is full (50 channels).").format(
                        category=main_category,
                    ),
                )
            if len(guild.channels) >= 500:
                raise RuntimeError(_("This server has reached the limit of 500 channels."))
            if not guild.me.guild_permissions.manage_channels:
                raise RuntimeError(
                    _(
                        "The category {category.mention} is full (50 channels), and I don't have the permission to create a new one.",
                    ).format(category=main_category),
                )
            try:
                new_category = await main_category.clone(
                    name=f"{main_category.name[:95]} {len(categories) + 1}",
                    reason=_("The tickets category {category.name} is full.").format(
                        category=main_category,
                    ),
                )
                await new_category.move(after=categories[-1])
            except discord.HTTPException as e:
                raise RuntimeError(
                    _("I couldn't create a new category.\n{error}").format(
                        error=box(str(e), lang="py"),
                    ),
                )
            await overflow_categories.set_raw(
                str(main_category.id),
                value=[category.id for category in categories[1:]] + [new_category.id],
            )
            return new_category

    async def delete_empty_category(self, category: discord.CategoryChannel | None, removed_channel_id: int) -> None:
        """Delete a category created by `get_category` if it no longer has any channel.

        Args:
            category: The previous category of the ticket channel.
            removed_channel_id: The ID of the ticket channel deleted or moved out of it.
        """
        if category is None:
            return
        overflow_categories = self.config.guild(category.guild).overflow_categories
        async with self.categories_locks.setdefault(category.guild.id, asyncio.Lock()):
            # The cache may still contain the channel just deleted or moved.
            if any(channel.id != removed_channel_id for channel in category.channels):
                return
            all_overflow_categories = await overflow_categories()
            for main_category_id, categories_ids in all_overflow_categories.items():
                if category.id in categories_ids:
                    break
            else:
                return
            try:
                await category.delete(reason=_("Empty tickets category."))
            except discord.HTTPException:
                return
            categories_ids.remove(category.id)
            await overflow_categories.set_raw(main_category_id, value=categories_ids)

    async def load_tickets(self) -> None:
        await self.bot.wait_until_red_ready()
        try:
            view: OwnerCloseConfirmation = OwnerCloseConfirmation(cog=self)
            self.bot.add_view(view)
            self.views["OwnerCloseConfirmation"] = view
            view: ClosedTicketControls = ClosedTicketControls(cog=self)
            self.bot.add_view(view)
            self.views["ClosedTicketControls"] = view
            for guild_id, guild_data in (await self.config.all_guilds()).items():
                for ticket_id, ticket_data in guild_data["tickets"].items():
                    try:
                        ticket = Ticket(bot=self.bot, cog=self, **ticket_data)
                        self.tickets.setdefault(guild_id, {})[int(ticket_id)] = ticket
                        view: TicketView = TicketView(cog=self, ticket=ticket)
                        view._message = ticket.message
                        await view._update()
                        self.bot.add_view(view, message_id=ticket.message_id)
                        if ticket.message is not None:
                            self.views[ticket.message] = view
                    except Exception as e:
                        self.logger.error(
                            f"Error when loading the ticket #{ticket_id} in the guild {guild_id}.",
                            exc_info=e,
                        )
                for message, components in guild_data["buttons_dropdowns"].items():
                    try:
                        channel_id, message_id = (int(x) for x in str(message).split("-"))
                        view: CreateTicketView = CreateTicketView(cog=self, components=components)
                        self.bot.add_view(view, message_id=message_id)
                        self.views[
                            self.bot.get_partial_messageable(
                                channel_id,
                                guild_id=guild_id,
                            ).get_partial_message(message_id)
                        ] = view
                    except Exception as e:
                        self.logger.error(
                            f"Error when loading the components of the message `{message}` in the guild {guild_id}.",
                            exc_info=e,
                        )
        except Exception as e:
            self.logger.error("Error when loading the tickets.", exc_info=e)
        self.loops.append(
            Loop(
                cog=self,
                name="Check Tickets",
                function=self.check_tickets,
                minutes=1,
            ),
        )

    async def check_tickets(self) -> None:
        for guild_id, tickets in self.tickets.copy().items():
            for ticket in tickets.copy().values():
                try:
                    await self.check_ticket(ticket)
                except Exception as e:
                    self.logger.error(
                        f"Error when checking the ticket #{ticket.id} in the guild {guild_id}.",
                        exc_info=e,
                    )

    async def check_ticket(self, ticket: Ticket) -> None:
        if ticket.guild is None:
            try:
                await self.bot.fetch_guild(ticket.guild_id)
            except discord.NotFound:
                await ticket.delete()
            return
        if ticket.channel is None:
            try:
                if await ticket.resolve_channel() is None:
                    return
            except discord.NotFound:
                await ticket.delete()
                return
            except discord.HTTPException:
                return
        config = await ticket.get_config()
        if not ticket.is_closed and ticket.owner is None and config["close_on_leave"]:
            try:
                await ticket.guild.fetch_member(ticket.owner_id)
            except discord.NotFound:
                await ticket.close()
        if (
            ticket.is_closed
            and config["auto_delete_on_close"] is not None
            and ticket.closed_at is not None
            and dt.datetime.now(tz=dt.timezone.utc) - ticket.closed_at
            > dt.timedelta(hours=config["auto_delete_on_close"])
        ):
            await ticket.delete_channel(None)  # That's a setting, so no deleter.

    @commands.Cog.listener()
    async def on_raw_thread_delete(self, payload: discord.RawThreadDeleteEvent) -> None:
        if (
            ticket := self.get_ticket_from_channel(payload.guild_id, payload.thread_id)
        ) is not None:
            ticket._channel = None

    async def on_settings_profile_rename(
        self,
        ctx: commands.Context,
        old_profile: str,
        profile: str,
    ) -> None:
        async with self.config.guild(ctx.guild).all() as guild_data:
            for ticket_data in guild_data.get("tickets", {}).values():
                if ticket_data.get("profile", "main") == old_profile:
                    ticket_data["profile"] = profile
            for components in guild_data.get("buttons_dropdowns", {}).values():
                for item in (
                    *components.get("buttons", {}).values(),
                    *components.get("dropdown_options", {}).values(),
                ):
                    if item.get("profile", "main") == old_profile:
                        item["profile"] = profile
        for ticket in self.tickets.get(ctx.guild.id, {}).values():
            if ticket.profile == old_profile:
                ticket.profile = profile

    @commands.Cog.listener("on_message_edit")
    async def close_after_dank_payout(
        self,
        before: discord.Message,
        after: discord.Message,
    ) -> None:
        message = after
        if (
            message.guild is None
            or not message.author.bot
            or message.author.id != DANK_MEMER_BOT_ID
            or message.interaction_metadata is None
            or message.content
            or message.embeds
            or not message.components
            or not isinstance(message.components[0], discord.components.Container)
            or not isinstance(message.components[0].children[0], discord.components.TextDisplay)
        ):
            return
        description = message.components[0].children[0].content
        if not description.startswith("Successfully paid ") or not description.endswith(
            " from the server's pool!",
        ):
            return
        if (
            ticket := discord.utils.get(
                self.tickets.get(message.guild.id, {}).values(),
                channel_id=message.channel.id,
            )
        ) is None:
            return
        if ticket.is_closed:
            return
        if not await self.config.guild(message.guild).profiles.get_raw(
            ticket.profile,
            "close_after_dank_payout",
            default=False,
        ):
            return
        await ticket.close(message.interaction_metadata.user)

    def is_support(ignore_owner: bool = False):  # noqa: N805
        async def predicate(ctx: commands.Context | discord.Interaction) -> bool:
            bot = ctx.client if isinstance(ctx, discord.Interaction) else ctx.bot
            author = ctx.user if isinstance(ctx, discord.Interaction) else ctx.author
            if isinstance(ctx, discord.Interaction):
                author_permissions, bot_permissions = ctx.permissions, ctx.app_permissions
            else:
                author_permissions = ctx.channel.permissions_for(author)
                bot_permissions = ctx.channel.permissions_for(ctx.guild.me)
            if (
                not author_permissions.view_channel
                or not (bot_permissions.send_messages or bot_permissions.send_messages_in_threads)
            ) and author.id not in bot.owner_ids:
                return False
            cog = bot.get_cog("Tickets")
            if (
                ticket := (ctx.data if isinstance(ctx, discord.Interaction) else ctx.kwargs).get(
                    "ticket",
                )
            ) is not None or (
                ticket := cog.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)
            ) is not None:
                profile = ticket.profile
            else:
                profile = "main"
            return (
                (ticket is not None and ticket.owner == author and not ignore_owner)
                or await bot.is_admin(author)
                or author.guild_permissions.manage_guild
                or any(
                    author.get_role(role_id) is not None
                    for role_id in await cog.config.guild(ctx.guild).profiles.get_raw(
                        profile,
                        "support_roles",
                        default=[],
                    )
                )
            )

        return commands.check(predicate)

    def is_support_any_profile():
        async def predicate(ctx: commands.Context | discord.Interaction) -> bool:
            bot = ctx.client if isinstance(ctx, discord.Interaction) else ctx.bot
            author = ctx.user if isinstance(ctx, discord.Interaction) else ctx.author
            cog = bot.get_cog("Tickets")
            return await cog.is_support.__func__().predicate(ctx) or any(
                author.get_role(role_id) is not None
                for data in (await cog.config.guild(ctx.guild).profiles()).values()
                for role_id in data["support_roles"]
            )

        return commands.check(predicate)

    async def send_ticket_log(self, ticket: Ticket) -> None:
        if (
            (guild := ticket.guild) is not None
            and (logs_channel_id := (await ticket.get_config())["logs_channel"]) is not None
            and (logs_channel := guild.get_channel_or_thread(logs_channel_id)) is not None
        ):
            try:
                view: discord.ui.View = discord.ui.View()
                view.add_item(
                    discord.ui.Button(
                        label=_("Jump to Ticket"),
                        style=discord.ButtonStyle.link,
                        url=ticket.message.jump_url,
                    ),
                )
                await logs_channel.send(
                    embed=await ticket.get_embed(for_logging=True),
                    view=view,
                )
            except discord.HTTPException as e:
                self.logger.error(
                    f"Error when sending the log for the ticket #{ticket.id} in the channel `{logs_channel.name}` ({logs_channel.id}) in the guild `{guild.name}` ({guild.id}).",
                    exc_info=e,
                )

    async def create_ticket(
        self,
        ctx_interaction: commands.Context | discord.Interaction,
        profile: str,
        owner: discord.Member,
        reason: str | None = None,
        **kwargs,
    ) -> None:
        guild = ctx_interaction.guild

        try:
            config = await self.config.guild(guild).profiles.get_raw(profile)
        except KeyError:
            raise commands.UserFeedbackCheckFailure(_("This profile doesn't exist anymore."))
        creating_modal = config["creating_modal"]
        if (
            creating_modal is None
            and reason is None
            and isinstance(ctx_interaction, discord.Interaction)
            and not config.get("disable_default_open_modal", False)
        ):
            final_modal = [
                {
                    "label": "Reason:",
                    "style": discord.TextStyle.paragraph.value,
                    "required": True,
                    "default": None,
                    "placeholder": "Enter the reason for creating the ticket...",
                    "min_length": 1,
                    "max_length": 1000,
                },
            ]
        else:
            final_modal = creating_modal
        owner_answers = {}
        if final_modal is not None:
            modal: discord.ui.Modal = discord.ui.Modal(
                title=_("Create a Ticket"),
                timeout=10 * 60,
            )
            modal.on_submit = lambda interaction: interaction.response.defer()
            text_inputs = []
            for text_input_kwargs in final_modal:
                if not text_input_kwargs["label"].endswith((":", "?")):
                    text_input_kwargs["label"] += ":"
                text_input_kwargs["style"] = discord.TextStyle(text_input_kwargs["style"])
                text_input: discord.ui.TextInput = discord.ui.TextInput(**text_input_kwargs)
                modal.add_item(text_input)
                text_inputs.append(text_input)
            if isinstance(ctx_interaction, discord.Interaction):
                await ctx_interaction.response.send_modal(modal)
            else:
                view: discord.ui.View = discord.ui.View(timeout=180)

                async def interaction_check(interaction: discord.Interaction):
                    if interaction.user != owner and interaction.user != (
                        ctx_interaction.user
                        if isinstance(ctx_interaction, discord.Interaction)
                        else ctx_interaction.author
                    ):
                        await interaction.response.send_message(
                            _("Only the ticket owner can fill the answers."),
                            ephemeral=True,
                        )
                        return False
                    return True

                view.interaction_check = interaction_check

                async def on_timeout():
                    try:
                        await view._message.delete()
                    except discord.HTTPException:
                        pass

                view.on_timeout = on_timeout
                button: discord.ui.Button = discord.ui.Button(
                    emoji="❓",
                    label=_("Fill Answers"),
                )

                async def callback(interaction: discord.Interaction):
                    await view.on_timeout()
                    view.stop()
                    await interaction.response.send_modal(modal)

                button.callback = callback
                view.add_item(button)
                view._message = await ctx_interaction.reply(view=view)
                timeout = await view.wait()
                if timeout:
                    return
            timeout = await modal.wait()
            if timeout:
                return
            if creating_modal is None:
                reason = text_inputs[0].value.strip() or None
            else:
                owner_answers = {
                    text_input.label: text_input.value.strip()
                    for text_input in text_inputs
                    if text_input.value.strip()
                }
        elif isinstance(ctx_interaction, discord.Interaction):
            await ctx_interaction.response.defer(ephemeral=True, thinking=True)

        ticket: Ticket = Ticket(
            bot=self.bot,
            cog=self,
            guild_id=guild.id,
            id=0,  # Reserved by `Ticket.create`.
            owner_id=owner.id,
            profile=profile,
            **kwargs,
            reason=reason,
            owner_answers=owner_answers,
        )
        try:
            await ticket.create()
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))
        except discord.HTTPException as e:
            self.logger.error(
                f"Error when creating a ticket for {owner} ({owner.id}) in the guild `{guild.name}` ({guild.id}).",
                exc_info=e,
            )
            raise commands.UserFeedbackCheckFailure(
                _("I couldn't create the ticket.\n{error}").format(error=box(str(e), lang="py")),
            )

        if isinstance(ctx_interaction, discord.Interaction):
            await ctx_interaction.followup.send(
                _(
                    "❓ Your ticket has been created! Please wait for a staff member to assist you in {channel.mention}.",
                ).format(channel=ticket.channel),
                ephemeral=True,
            )

    @commands.guild_only()
    @commands.hybrid_group(aliases=["tickets"])
    async def ticket(self, ctx: commands.Context) -> None:
        """Create, manage and list tickets."""

    @ticket.command(aliases=["+"])
    async def create(
        self,
        ctx: commands.Context,
        profile: ProfileConverter | None = "main",
        *,
        reason: commands.Range[str, 1, 1000] = None,
    ) -> None:
        """Create a ticket."""
        await self.create_ticket(ctx, profile, ctx.author, reason=reason)

    @commands.admin_or_permissions(manage_guild=True)
    @ticket.command()
    async def createfor(
        self,
        ctx: commands.Context,
        owner: discord.Member,
        profile: ProfileConverter | None = "main",
        *,
        reason: commands.Range[str, 1, 1000] = None,
    ) -> None:
        """Create a ticket for a member."""
        await self.create_ticket(ctx, profile, owner, reason=reason)

    @commands.bot_has_permissions(embed_links=True)
    @is_support(ignore_owner=True)
    @ticket.command()
    async def settings(self, ctx: commands.Context, profile: str | None = None) -> None:
        """Show Tickets settings."""
        profiles = await self.config.guild(ctx.guild).profiles()
        if profile is None:
            embed: discord.Embed = discord.Embed(
                title=_("Tickets — Settings — Profiles"),
                description="\n".join([f"- `{profile}`" for profile in profiles]),
                color=await ctx.embed_color(),
            )
            await ctx.send(embed=embed)
            return
        if profile not in profiles:
            raise commands.UserFeedbackCheckFailure(_("This profile doesn't exist."))
        config = profiles[profile]
        embeds = [
            discord.Embed(
                title=_("Tickets — Settings — Profile `{profile}`").format(profile=profile),
                color=await ctx.embed_color(),
            ),
        ]
        forum_channel = (
            ctx.guild.get_channel_or_thread(config.get("forum_channel"))
            if config.get("forum_channel")
            else None
        )
        embeds.append(
            discord.Embed(
                title=_("Settings:"),
                description=_(
                    "- Enabled: {enabled}\n"
                    "- Max Open Tickets By Member: {max_open_tickets_by_member}\n"
                    "- Creating Modal: {creating_modal}\n"
                    "- Channel Name: {channel_name}\n"
                    "- Welcome Message: {welcome_message}\n"
                    "- Custom Message: {custom_message}\n"
                    "- Close/Reopen Reason Modal: {close_reopen_reason_modal}\n"
                    "- Create Modlog Case: {create_modlog_case}\n"
                    "- Transcripts: {transcripts}\n"
                    "- Always Include Item Label: {always_include_item_label}\n"
                    "- Disable Default Open Modal: {disable_default_open_modal}\n\n"
                    "- Support Roles: {support_roles}\n"
                    "- Ping Roles: {ping_roles}\n"
                    "- Speak Roles: {speak_roles}\n"
                    "- View Roles: {view_roles}\n"
                    "- Whitelist Roles: {whitelist_roles}\n"
                    "- Blacklist Roles: {blacklist_roles}\n\n"
                    "- Forum Channel: {forum_channel}\n"
                    "- Forum Tags: {forum_tags}\n"
                    "- Category Open: {category_open}\n"
                    "- Category Closed: {category_closed}\n"
                    "- Auto Create Categories: {auto_create_categories}\n"
                    "- Logs Channel: {logs_channel}\n\n"
                    "- Owner Close Confirmation: {owner_close_confirmation}\n"
                    "- Owner Can Close: {owner_can_close}\n"
                    "- Owner Can Reopen: {owner_can_reopen}\n"
                    "- Owner Can Add Members: {owner_can_add_members}\n"
                    "- Owner Can Remove Members: {owner_can_remove_members}\n"
                    "- Close On Leave: {close_on_leave}\n"
                    "- Auto Delete On Close: {auto_delete_on_close}\n\n"
                    "- Emoji Claim: {emoji_claim}\n"
                    "- Emoji Unclaim: {emoji_unclaim}\n"
                    "- Emoji Close: {emoji_close}\n"
                    "- Emoji Reopen: {emoji_reopen}\n"
                    "- Emoji Lock: {emoji_lock}\n"
                    "- Emoji Unlock: {emoji_unlock}\n"
                    "- Emoji Transcript: {emoji_transcript}\n"
                    "- Emoji Delete: {emoji_delete}",
                ).format(
                    enabled=config["enabled"],
                    max_open_tickets_by_member=config["max_open_tickets_by_member"],
                    creating_modal=_("Set.") if config["creating_modal"] is not None else "...",
                    channel_name=config["channel_name"] or "...",
                    welcome_message=config.get("welcome_message") or "...",
                    custom_message=config["custom_message"] or "...",
                    close_reopen_reason_modal=config["close_reopen_reason_modal"],
                    create_modlog_case=config["create_modlog_case"],
                    transcripts=config["transcripts"],
                    always_include_item_label=config["always_include_item_label"],
                    disable_default_open_modal=config.get("disable_default_open_modal", False),
                    support_roles=humanize_list(
                        [
                            role.mention
                            for role_id in config["support_roles"]
                            if (role := ctx.guild.get_role(role_id)) is not None
                        ],
                    )
                    or "...",
                    ping_roles=humanize_list(
                        [
                            role.mention
                            for role_id in config["ping_roles"]
                            if (role := ctx.guild.get_role(role_id)) is not None
                        ],
                    )
                    or "...",
                    speak_roles=humanize_list(
                        [
                            role.mention
                            for role_id in config.get("speak_roles", [])
                            if (role := ctx.guild.get_role(role_id)) is not None
                        ],
                    )
                    or "...",
                    view_roles=humanize_list(
                        [
                            role.mention
                            for role_id in config["view_roles"]
                            if (role := ctx.guild.get_role(role_id)) is not None
                        ],
                    )
                    or "...",
                    whitelist_roles=humanize_list(
                        [
                            role.mention
                            for role_id in config["whitelist_roles"]
                            if (role := ctx.guild.get_role(role_id)) is not None
                        ],
                    )
                    or "...",
                    blacklist_roles=humanize_list(
                        [
                            role.mention
                            for role_id in config["blacklist_roles"]
                            if (role := ctx.guild.get_role(role_id)) is not None
                        ],
                    )
                    or "...",
                    forum_channel=forum_channel.mention if forum_channel is not None else "...",
                    forum_tags=(
                        (
                            humanize_list(
                                [
                                    f"`{f'{tag.emoji} ' if tag.emoji is not None else ''}{tag.name}`"
                                    for tag_id in config["forum_tags"]
                                    if (tag := forum_channel.get_tag(tag_id)) is not None
                                ],
                            )
                            or "..."
                        )
                        if forum_channel is not None
                        else "..."
                    ),
                    category_open=(
                        category.mention
                        if (category := ctx.guild.get_channel(config["category_open"])) is not None
                        else "..."
                    ),
                    category_closed=(
                        category.mention
                        if (category := ctx.guild.get_channel(config["category_closed"]))
                        is not None
                        else "..."
                    ),
                    auto_create_categories=config.get("auto_create_categories", False),
                    logs_channel=(
                        channel.mention
                        if (channel := ctx.guild.get_channel_or_thread(config["logs_channel"]))
                        is not None
                        else "..."
                    ),
                    owner_close_confirmation=config["owner_close_confirmation"],
                    owner_can_close=config["owner_can_close"],
                    owner_can_reopen=config["owner_can_reopen"],
                    owner_can_add_members=config["owner_can_add_members"],
                    owner_can_remove_members=config["owner_can_remove_members"],
                    close_on_leave=config["close_on_leave"],
                    auto_delete_on_close=config["auto_delete_on_close"],
                    emoji_claim=config["emojis"]["claim"],
                    emoji_unclaim=config["emojis"]["unclaim"],
                    emoji_close=config["emojis"]["close"],
                    emoji_reopen=config["emojis"]["reopen"],
                    emoji_lock=config["emojis"]["lock"],
                    emoji_unlock=config["emojis"]["unlock"],
                    emoji_transcript=config["emojis"]["transcript"],
                    emoji_delete=config["emojis"]["delete"],
                ),
                color=await ctx.embed_color(),
            ),
        )
        await Menu(pages=[{"embeds": embeds}]).start(ctx)

    @is_support_any_profile()
    @ticket.command(aliases=["infos"])
    async def show(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Show a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        await ctx.send(embed=await ticket.get_embed(for_logging=True))

    @is_support_any_profile()
    @ticket.command()
    async def list(
        self,
        ctx: commands.Context,
        short: bool = False,
        claimed: bool = False,
        status: typing.Literal[
            "all",
            "open",
            "claimed",
            "unclaimed",
            "closed",
            "appeal_approved",
        ] = "open",
        *,
        owner: discord.Member | None = None,
    ) -> None:
        """List tickets."""
        if not (tickets := self.tickets.get(ctx.guild.id)):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        tickets_to_display = []
        for ticket in tickets.values():
            try:
                channel = await ticket.resolve_channel()
            except discord.HTTPException:
                channel = None
            if (
                channel is None or not channel.permissions_for(ctx.author).view_channel
            ) and ctx.author.id not in ctx.bot.owner_ids:
                continue
            if owner is not None and ticket.owner != owner:
                continue
            if claimed and (
                ticket.is_closed or not ticket.is_claimed or ctx.author != ticket.claimed_by
            ):
                continue
            if (
                status == "open"
                and ticket.is_closed
                or status == "claimed"
                and (ticket.is_closed or not ticket.is_claimed)
                or status == "unclaimed"
                and (ticket.is_closed or ticket.is_claimed)
                or status == "closed"
                and not ticket.is_closed
                or status == "appeal_approved"
                and not ticket.is_appeal_approved
            ):
                continue
            tickets_to_display.append(ticket)
        if not short:
            embeds = [await ticket.get_embed(for_logging=True) for ticket in tickets_to_display]
        else:
            embed: discord.Embed = discord.Embed(
                title=_("{len_tickets} Ticket{s}").format(
                    len_tickets=len(tickets_to_display),
                    s="s" if len(tickets_to_display) > 1 else "",
                ),
                color=await ctx.embed_color(),
                timestamp=ctx.message.created_at,
            )
            embed.set_footer(text=ctx.guild.name, icon_url=get_non_animated_asset(ctx.guild.icon))
            BREAK_LINE = "\n"
            description = "\n".join(
                [
                    f"• **#{ticket.id}** **{'CLOSED' if ticket.is_closed else ('CLAIMED' if ticket.is_claimed else 'OPEN')}** - {ticket.owner.mention if ticket.owner is not None else '[Unknown]'} - <#{ticket.channel_id}> - {(ticket.reason or '').split(BREAK_LINE)[0][:30]}"
                    for ticket in tickets_to_display
                ],
            )
            pages = list(pagify(description, page_length=6000))
            embeds = []
            for page in pages:
                e = embed.copy()
                e.description = page
                embeds.append(e)
        await Menu(pages=embeds, page_start=-1).start(ctx)

    @is_support()
    @ticket.command()
    async def close(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Close a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.close(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support()
    @ticket.command(aliases=["open"])
    async def reopen(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Reopen a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.reopen(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support(ignore_owner=True)
    @ticket.command()
    async def claim(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Claim a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.claim(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support(ignore_owner=True)
    @ticket.command()
    async def unclaim(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Unclaim a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.unclaim(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support(ignore_owner=True)
    @ticket.command()
    async def lock(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Lock a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.lock(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support(ignore_owner=True)
    @ticket.command()
    async def unlock(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Unlock a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.unlock(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support(ignore_owner=True)
    @ticket.command()
    async def approveappeal(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Approve an appeal."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.approve_appeal(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support()
    @ticket.command(aliases=["add"])
    async def addmember(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
        *,
        member: discord.Member,
    ) -> None:
        """Add a member to a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.add_member(member, ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support()
    @ticket.command(aliases=["remove"])
    async def removemember(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
        *,
        member: discord.Member,
    ) -> None:
        """Remove a member from a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.remove_member(member, ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_support()
    @ticket.command(aliases=["transcript"])
    async def export(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Export a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            transcript = await ticket.export()
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))
        message = await ctx.send(
            _("📜 Here is the transcript of this ticket!"),
            file=transcript,
        )
        view: discord.ui.View = discord.ui.View()
        view.add_item(
            discord.ui.Button(
                label=_("View Transcript"),
                style=discord.ButtonStyle.link,
                url=f"https://mahto.id/chat-exporter?url={message.attachments[0].url}",
            ),
        )
        await message.edit(view=view)

    @is_support(ignore_owner=True)
    @ticket.command()
    async def delete(
        self,
        ctx: commands.Context,
        ticket: TicketConverter | None = None,
    ) -> None:
        """Delete a ticket."""
        if (
            ticket is None
            and (ticket := self.get_ticket_from_channel(ctx.guild.id, ctx.channel.id)) is None
        ):
            raise commands.UserFeedbackCheckFailure(_("No ticket found."))
        try:
            await ticket.delete_channel(ctx.author)
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @commands.admin_or_permissions(manage_guild=True)
    @ticket.command()
    async def recover(
        self,
        ctx: commands.Context,
        *,
        channel: discord.TextChannel | discord.Thread = commands.CurrentChannel,
    ) -> None:
        """Recover a ticket from a channel."""
        if self.get_ticket_from_channel(ctx.guild.id, channel.id) is not None:
            raise commands.UserFeedbackCheckFailure(
                _("This channel is already linked to a ticket."),
            )
        if (
            first_message := await anext(
                (message async for message in channel.history(limit=1, oldest_first=True)),
                None,
            )
        ) is None:
            raise commands.UserFeedbackCheckFailure(_("No messages found in this channel."))
        if first_message.author != ctx.guild.me:
            raise commands.UserFeedbackCheckFailure(
                _("The first message in this channel must be sent by me."),
            )
        if not first_message.embeds:
            raise commands.UserFeedbackCheckFailure(
                _("The first message in this channel must contain an embed."),
            )
        embed = first_message.embeds[0]
        if (owner_match := re.search(r"\((\d+)\)\s*$", embed.author.name or "")) is None:
            raise commands.UserFeedbackCheckFailure(
                _(
                    "The embed of the first message in this channel must have the author set to the ticket owner.",
                ),
            )
        owner_id = int(owner_match[1])
        if (title_match := re.search(r"#(\d+)\s*\[(.+)\]", embed.title or "")) is None:
            raise commands.UserFeedbackCheckFailure(
                _("The embed of the first message in this channel must be a ticket embed."),
            )
        old_id, profile = int(title_match[1]), title_match[2]
        warnings = []
        if profile not in await self.config.guild(ctx.guild).profiles():
            warnings.append(
                _(
                    "The profile `{profile}` doesn't exist anymore, so the ticket has been recovered with the `main` profile.",
                ).format(profile=profile),
            )
            profile = "main"
        if (ticket_id := await self.get_ticket_id(ctx.guild, wanted_id=old_id)) != old_id:
            warnings.append(
                _(
                    "The id `#{old_id}` is already used by another ticket, so the id `#{ticket_id}` has been used.",
                ).format(old_id=old_id, ticket_id=ticket_id),
            )

        reason_field = next(
            (field for field in embed.fields if field.name in (_("Reason:"), "Reason:")),
            None,
        )
        answers_embed = next((e for e in first_message.embeds[1:] if e.fields or e.title), None)
        now = dt.datetime.now(tz=dt.timezone.utc)
        is_claimed = embed.color == discord.Color.blue()
        is_closed = embed.color == discord.Color.red()
        ticket: Ticket = Ticket(
            bot=self.bot,
            cog=self,
            guild_id=ctx.guild.id,
            id=ticket_id,
            owner_id=owner_id,
            channel_id=channel.id,
            message_id=first_message.id,
            profile=profile,
            reason=(reason_field.value.removeprefix(">>> ") if reason_field is not None else None),
            category_label=answers_embed.title if answers_embed is not None else None,
            owner_answers=(
                {field.name: field.value.removeprefix(">>> ") for field in answers_embed.fields}
                if answers_embed is not None
                else {}
            ),
            opened_at_timestamp=int((embed.timestamp or first_message.created_at).timestamp()),
            is_claimed=is_claimed,
            claimed_at_timestamp=int(now.timestamp()) if is_claimed else None,
            is_closed=is_closed,
            closed_at_timestamp=int(now.timestamp()) if is_closed else None,
            members_ids=(
                [
                    target.id
                    for target, overwrite in channel.overwrites.items()
                    if isinstance(target, discord.Member)
                    and target.id not in (owner_id, ctx.guild.me.id)
                    and overwrite.read_messages
                ]
                if not isinstance(channel, discord.Thread)
                else []
            ),
        )
        ticket.channel = channel
        await ticket.save()

        if (old_view := self.views.pop(first_message, None)) is not None:
            old_view.stop()
        view: TicketView = TicketView(cog=self, ticket=ticket)
        view._message = ticket.message
        await view._update()
        self.bot.add_view(view, message_id=first_message.id)
        self.views[ticket.message] = view
        try:
            await first_message.edit(embeds=await ticket.get_embeds(), view=view)
        except discord.HTTPException as e:
            warnings.append(_("I couldn't edit the ticket message: {error}").format(error=e))
        try:
            if isinstance(channel, discord.Thread):
                await channel.edit(
                    name=await ticket.channel_name(forum_channel=True),
                    reason=_("Reverting channel name for ticket recovery."),
                )
            else:
                await channel.edit(
                    name=await ticket.channel_name(forum_channel=False),
                    overwrites=await ticket.get_channel_overwrites(),
                    reason=_("Reverting channel name and overwrites for ticket recovery."),
                )
        except discord.HTTPException as e:
            warnings.append(_("I couldn't edit the channel: {error}").format(error=e))
        await ctx.send(
            "\n".join(
                [
                    _("✅ The ticket #{ticket.id} has been recovered in {channel.mention}.").format(
                        ticket=ticket,
                        channel=channel,
                    ),
                    *(f"⚠️ {warning}" for warning in warnings),
                ],
            ),
        )

    @commands.guild_only()
    @commands.admin_or_permissions(manage_guild=True)
    @commands.hybrid_group()
    async def settickets(self, ctx: commands.Context) -> None:
        """Commands to configure Tickets."""

    @commands.bot_has_permissions(embed_links=True)
    @settickets.command()
    async def setup(self, ctx: commands.Context) -> None:
        """Help to setup Tickets."""
        embeds = []
        embeds.append(
            discord.Embed(
                title=_("Getting Started (Required Steps):"),
                description=_(
                    "**1.** Enable the profile system with `{ctx.prefix}settickets enabled <profile> True`.\n"
                    "**2.** Set the support roles with `{ctx.prefix}settickets supportroles <profile> <roles...>`.\n"
                    "**3.** Set the forum channel/text channel with `{ctx.prefix}settickets forumchannel <profile> <channel>`.\n"
                    "   **Or** set the open and closed (optional) categories with `{ctx.prefix}settickets categoryopen <profile> <category>` and `{ctx.prefix}settickets categoryclosed <profile> <category>`.\n"
                    "**4.** Eventually, set the ping roles with `{ctx.prefix}settickets pingroles <profile> <roles...>`.\n"
                    "**5.** Eventually, set the logs channel with `{ctx.prefix}settickets logschannel <profile> <channel>`.\n"
                    "**6.** Eventually, set the whitelist or blacklist roles with `{ctx.prefix}settickets whitelistroles <profile> <roles...>` and `{ctx.prefix}settickets blacklistroles <profile> <roles...>`.\n"
                    "**7.** Eventually, set the forum tags with `{ctx.prefix}settickets forumtags <profile> <tags...>`.\n"
                    "**8.** Eventually, set the custom message with `{ctx.prefix}settickets custommessage <profile> <message>`.\n"
                    "**9.** Eventually, set a creating modal with `{ctx.prefix}settickets creatingmodal <profile> <modal>`.",
                ).format(ctx=ctx),
                color=await ctx.embed_color(),
            ),
        )
        embeds.append(
            discord.Embed(
                title=_(
                    "Look at all the different settings with `{ctx.prefix}tickets settings`.",
                ).format(ctx=ctx),
                color=await ctx.embed_color(),
            ),
        )
        embeds.append(
            discord.Embed(
                title=_("Buttons & Dropdowns:"),
                description=_(
                    "You can add buttons and dropdowns to messages to create tickets.\n"
                    "- Use `{ctx.clean_prefix}settickets addbutton <message> [profile=main] [emoji] [style=secondary] <label>` to add a button to a message.\n"
                    "- Use `{ctx.clean_prefix}settickets adddropdownoption <message> [profile=main] [emoji] <label> [description]` to add an option to a dropdown.\n"
                    "- Use `{ctx.clean_prefix}settickets clearmessage <message>` to remove them.",
                ).format(ctx=ctx),
                color=await ctx.embed_color(),
            ),
        )
        await Menu(pages=[{"embeds": embeds}]).start(ctx)

    @settickets.command()
    async def addbutton(
        self,
        ctx: commands.Context,
        message: MyMessageConverter,
        profile: ProfileConverter | None,
        emoji: Emoji | None,
        style: typing.Literal["1", "2", "3", "4"] | None = "2",
        *,
        label: commands.Range[str, 1, 100] | None = None,
    ) -> None:
        """Add a button to a message.

        (Use the number for the color.)
        • `primary`: 1
        • `secondary`: 2
        • `success`: 3
        • `danger`: 4
        # Aliases
        • `blurple`: 1
        • `grey`: 2
        • `gray`: 2
        • `green`: 3
        • `red`: 4
        """
        profile = profile or "main"
        if emoji is None and label is None:
            raise commands.UserFeedbackCheckFailure(
                _("You have to specify at least an emoji or a label."),
            )
        buttons_dropdowns = await self.config.guild(ctx.guild).buttons_dropdowns()
        if f"{message.channel.id}-{message.id}" not in buttons_dropdowns:
            if message.components:
                raise commands.UserFeedbackCheckFailure(_("This message already has components."))
            components = buttons_dropdowns[f"{message.channel.id}-{message.id}"] = {
                "buttons": {},
                "dropdown_options": {},
            }
        else:
            components = buttons_dropdowns[f"{message.channel.id}-{message.id}"]
        if len(components["buttons"]) >= 20:
            raise commands.UserFeedbackCheckFailure(
                _("You can't add more than 20 buttons for one message."),
            )
        config_identifier = CogsUtils.generate_key(length=5, existing_keys=components["buttons"])
        components["buttons"][config_identifier] = {
            "emoji": f"{getattr(emoji, 'id', emoji)}" if emoji is not None else None,
            "label": label,
            "style": int(style),
            "profile": profile,
        }
        if message in self.views:
            self.views.pop(message).stop()
        view: CreateTicketView = CreateTicketView(
            cog=self,
            components=components,
        )
        message = await message.edit(view=view)
        self.views[message] = view
        await self.config.guild(ctx.guild).buttons_dropdowns.set(buttons_dropdowns)

    @settickets.command()
    async def adddropdownoption(
        self,
        ctx: commands.Context,
        message: MyMessageConverter,
        profile: ProfileConverter | None,
        emoji: Emoji | None,
        label: commands.Range[str, 1, 100],
        description: commands.Range[str, 1, 100] = None,
    ) -> None:
        """Add an option to the dropdown of a message."""
        profile = profile or "main"
        buttons_dropdowns = await self.config.guild(ctx.guild).buttons_dropdowns()
        if f"{message.channel.id}-{message.id}" not in buttons_dropdowns:
            if message.components:
                raise commands.UserFeedbackCheckFailure(_("This message already has components."))
            components = buttons_dropdowns[f"{message.channel.id}-{message.id}"] = {
                "buttons": {},
                "dropdown_options": {},
            }
        else:
            components = buttons_dropdowns[f"{message.channel.id}-{message.id}"]
        if len(components["dropdown_options"]) >= 25:
            raise commands.UserFeedbackCheckFailure(
                _("I can't add more than 25 options for one dropdown."),
            )
        config_identifier = CogsUtils.generate_key(
            length=5,
            existing_keys=components["dropdown_options"],
        )
        components["dropdown_options"][config_identifier] = {
            "emoji": f"{getattr(emoji, 'id', emoji)}" if emoji is not None else None,
            "label": label,
            "description": description,
            "profile": profile,
        }
        if message in self.views:
            self.views.pop(message).stop()
        view: CreateTicketView = CreateTicketView(
            cog=self,
            components=components,
        )
        message = await message.edit(view=view)
        self.views[message] = view
        await self.config.guild(ctx.guild).buttons_dropdowns.set(buttons_dropdowns)

    @settickets.command()
    async def clearmessage(self, ctx: commands.Context, message: MyMessageConverter) -> None:
        """Clear the components of a message."""
        buttons_dropdowns = await self.config.guild(ctx.guild).buttons_dropdowns()
        if f"{message.channel.id}-{message.id}" not in buttons_dropdowns:
            raise commands.UserFeedbackCheckFailure(
                _("This message doesn't have components added with Tickets."),
            )
        buttons_dropdowns.pop(f"{message.channel.id}-{message.id}")
        if message in self.views:
            self.views.pop(message).stop()
        await message.edit(view=None)
        await self.config.guild(ctx.guild).buttons_dropdowns.set(buttons_dropdowns)

    @settickets.command(with_app_command=False)
    async def configureappeals(
        self,
        ctx: commands.Context,
        profile: ProfileConverter | None,
        guild_id: int,
        invite_code: str,
        moderator_role: discord.Role | None = None,
        category_open: discord.CategoryChannel | None = None,
        category_closed: discord.CategoryChannel | None = None,
        logs_channel: discord.TextChannel | discord.VoiceChannel | discord.Thread | None = None,
        button_channel: discord.TextChannel | discord.VoiceChannel | discord.Thread | None = None,
    ) -> None:
        """Configure the appeal feature."""
        profile = profile or "main"
        if (guild := self.bot.get_guild(guild_id)) is None:
            raise commands.UserFeedbackCheckFailure(
                _("This guild doesn't exist or the bot isn't in it."),
            )
        if guild.id == ctx.guild.id:
            raise commands.UserFeedbackCheckFailure(
                _("You can't configure appeal tickets for the same guild."),
            )
        if (member := guild.get_member(ctx.author.id)) is None:
            raise commands.UserFeedbackCheckFailure(
                _("You must be in the guild to configure the appeal feature."),
            )
        if not member.guild_permissions.manage_guild or not member.guild_permissions.ban_members:
            raise commands.UserFeedbackCheckFailure(
                _(
                    "You must have the `Manage Server` and `Ban Members` permissions in the guild to configure the appeal feature.",
                ),
            )
        if not guild.me.guild_permissions.ban_members:
            raise commands.UserFeedbackCheckFailure(
                _("I need the `Ban Members` permission in the guild to unban users."),
            )
        if (
            invite := await self.bot.fetch_invite(
                invite_code.removeprefix("https://").removeprefix("discord.gg/"),
            )
        ) is None:
            raise commands.UserFeedbackCheckFailure(_("This invite doesn't exist."))
        if invite.guild.id != guild.id:
            raise commands.UserFeedbackCheckFailure(_("This invite doesn't belong to the guild."))
        config = await self.config.guild(ctx.guild).profiles.get_raw(profile)
        config["enabled"] = True
        config["max_open_tickets_by_member"] = 1
        config["creating_modal"] = [
            {
                "label": "Why were you banned?",
                "style": 2,
                "required": True,
                "default": "",
                "placeholder": "",
                "min_length": None,
                "max_length": None,
            },
            {
                "label": "Why should we unban you?",
                "style": 2,
                "required": True,
                "default": "",
                "placeholder": "",
                "min_length": None,
                "max_length": None,
            },
            {
                "label": "How can you guarantee it won't happen again?",
                "style": 2,
                "required": True,
                "default": "",
                "placeholder": "",
                "min_length": None,
                "max_length": None,
            },
        ]
        if moderator_role is not None:
            if moderator_role.id not in config["support_roles"]:
                config["support_roles"].append(moderator_role.id)
            if moderator_role.id not in config["ping_roles"]:
                config["ping_roles"].append(moderator_role.id)
        if category_open is not None:
            config["category_open"] = category_open.id
            category_closed = category_closed or category_open
            config["category_closed"] = category_closed.id
        config["owner_close_confirmation"] = False
        config["owner_can_reopen"] = False
        config["close_on_leave"] = True
        config["transcripts"] = True
        if logs_channel is not None:
            config["logs_channel"] = logs_channel.id
        config["appeals"] = {
            "enabled": True,
            "guild_id": guild.id,
            "invite_code": invite.code,
        }
        await self.config.guild(ctx.guild).profiles.set_raw(profile, value=config)
        if button_channel is not None:
            embed: discord.Embed = discord.Embed(
                title=_("Appeal Ticket"),
                description=_(
                    "Click the button below to create an appeal ticket. If our team accepts your appeal, you will be unbanned from the server.",
                ),
                color=discord.Color.red(),
            )
            embed.set_footer(text=guild.name, icon_url=get_non_animated_asset(guild.icon))
            message = await button_channel.send(embed=embed)
            await self.addbutton(
                ctx,
                message=message,
                profile=profile,
                emoji="🛡️",
                style="4",
                label=_("Appeal"),
            )

    @commands.is_owner()
    @commands.bot_has_permissions(embed_links=True)
    @settickets.command(hidden=True)
    async def getdebugloopstatus(self, ctx: commands.Context) -> None:
        """Get an embed for check loop status."""
        embeds = [loop.get_debug_embed() for loop in self.loops]
        await Menu(pages=embeds).start(ctx)
