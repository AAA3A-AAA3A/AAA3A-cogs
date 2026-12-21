import asyncio
import base64
import datetime as dt
import functools
import secrets
import typing
from collections import Counter
from io import BytesIO

import discord
import numpy as np
import onetimepass
import qrcode
from PIL import Image, ImageDraw, ImageFont

from AAA3A_utils import Cog, CogsUtils, Loop, Menu
from redbot.core import Config, commands, modlog
from redbot.core.bot import Red
from redbot.core.i18n import Translator, cog_i18n
from redbot.core.utils.chat_formatting import box, humanize_list, pagify, text_to_file

from .constants import (
    WHITELIST_TYPES,
    Colors,
    Emojis,
    Levels,
    MemberEmojis,
)
from .modules import MODULES, Module
from .modules.dank_pool_protection import Payout, format_amount
from .utils import (
    WhitelistTypeConverter,
    clean_backticks,
    get_next_monday_timestamp,
    get_non_animated_asset,
)
from .views import (
    OBJECT_TYPING,
    ActionsView,
    DurationConverter,
    SettingsView,
    WhitelistView,
    get_or_fetch_member_or_user,
)

# Credits:
# General repo credits.
# Thanks to Wick's developers for some ideas of the features to include!
# Thanks to LDNOOBW for the premade lists of bad words in serveral languages (https://github.com/LDNOOBW/List-of-Dirty-Naughty-Obscene-and-Otherwise-Bad-Words)!

_: Translator = Translator("Security", __file__)


class ObjectConverter(commands.Converter):
    async def convert(self, ctx: commands.Context, argument: str) -> OBJECT_TYPING:
        for converter in (
            commands.MemberConverter,
            commands.RoleConverter,
            commands.TextChannelConverter,
            commands.VoiceChannelConverter,
            commands.CategoryChannelConverter,
            commands.ForumChannelConverter,
        ):
            try:
                return await converter().convert(ctx, argument)
            except commands.BadArgument:
                pass
        try:
            return discord.Webhook.from_url(argument)
        except ValueError:
            pass
        try:
            return await ctx.bot.fetch_webhook(argument)
        except discord.NotFound:
            pass
        raise commands.BadArgument(
            _(
                "Could not find a member, role, text channel, voice channel, category channel, or webhook.",
            ),
        )


class AuditLogActionConverter(commands.Converter):
    async def convert(self, ctx: commands.Context, argument: str) -> discord.AuditLogAction:
        try:
            action = discord.AuditLogAction[argument]
        except KeyError:
            raise commands.BadArgument(_("Invalid action."))
        return action


class AnyOrMemberOrUserConverter(commands.Converter):
    async def convert(
        self,
        ctx: commands.Context,
        argument: str,
    ) -> discord.Member | discord.User | None:
        if argument.lower() == "any":
            return None
        try:
            return await commands.MemberConverter().convert(ctx, argument)
        except commands.BadArgument:
            try:
                return await commands.UserConverter().convert(ctx, argument)
            except commands.BadArgument:
                raise commands.BadArgument(
                    _(
                        "Could not find a member or user with the provided argument. You can also use `any` to apply to any.",
                    ),
                )


@cog_i18n(_)
class Security(Cog):
    """Protect your servers from unwanted members, spam, but also from nuke attacks and more! This includes a quarantine/modlog system, and many modules like Auto Mod, Reports, Logging, Anti Nuke, Protected Roles, and more!"""

    __authors__: list[str] = ["AAA3A", "evanroby"]

    def __init__(self, bot: Red) -> None:
        super().__init__(bot=bot)

        self.config: Config = Config.get_conf(
            self,
            identifier=205192943327321000143939875896557571750,
            force_registration=True,
        )
        self.config.register_global(
            hidden_modules=[],
        )
        self.config.register_guild(
            quarantine_role=None,
            # ModLog.
            modlog_channel=None,
            modlog_ping_role=None,
            # Modules.
            modules={module.key_name(): module.default_config for module in MODULES},
            # Management.
            recovery_key=None,
            current_owner_id=None,
            weekly_stats={},
            weekly_digest_enabled=False,
            weekly_digest_next_timestamp=None,
            allow_bot_owners=False,
            logs=[],
        )
        self.config.register_member(
            level=None,
            whitelist={
                whitelist_type["value"]: False
                for whitelist_type in WHITELIST_TYPES
                if whitelist_type["members_roles"]
            },
            # Quarantine.
            quarantined=False,
            roles_before_quarantine=[],
            integration_role_permissions_before_quarantine=None,
            payouts=[],
        )
        self.config.register_role(
            whitelist={
                whitelist_type["value"]: False
                for whitelist_type in WHITELIST_TYPES
                if whitelist_type["members_roles"]
            },
        )
        self.config.register_channel(
            whitelist={
                whitelist_type["value"]: False
                for whitelist_type in WHITELIST_TYPES
                if whitelist_type["channels"] or whitelist_type["categories"]
            },
        )
        self.config.init_custom("webhook", 1)
        self.config.register_custom(
            "webhook",
            whitelist={
                whitelist_type["value"]: False
                for whitelist_type in WHITELIST_TYPES
                if whitelist_type["webhooks"]
            },
        )

        self.modules: dict[str, Module] = {}
        self.tasks: list[asyncio.Task] = []

    async def cog_load(self) -> None:
        await super().cog_load()
        for module in MODULES:
            module = module(self)
            self.modules[module.key_name()] = module
            await module.load()
        await modlog.register_casetypes(
            [
                {
                    "name": "quarantine",
                    "default_setting": True,
                    "image": Emojis.QUARANTINE.value,
                    "case_str": _("Quarantined"),
                },
                {
                    "name": "unquarantine",
                    "default_setting": True,
                    "image": Emojis.UNQUARANTINE.value,
                    "case_str": _("Unquarantined"),
                },
                {
                    "name": "timeout",
                    "default_setting": True,
                    "image": Emojis.TIMEOUT.value,
                    "case_str": _("Timed Out"),
                },
                {
                    "name": "untimeout",
                    "default_setting": True,
                    "image": Emojis.TIMEOUT.value,
                    "case_str": _("Untimed Out"),
                },
                {
                    "name": "notify",
                    "default_setting": True,
                    "image": Emojis.NOTIFY.value,
                    "case_str": _("Detected"),
                },
            ],
        )
        self.loops.append(
            Loop(
                cog=self,
                name="Cleanup Task",
                function=self.cleanup_task,
                minutes=1,
            ),
        )
        self.loops.append(
            Loop(
                cog=self,
                name="Weekly Digest",
                function=self.check_weekly_digest,
                days=1,
            ),
        )

    async def cog_unload(self) -> None:
        await super().cog_unload()
        for module in self.modules.values():
            await module.unload()
        self.modules.clear()
        for task in self.tasks:
            task.cancel()
        self.tasks.clear()

    async def red_delete_data_for_user(self, *, requester: str, user_id: int) -> None:
        """Delete the user's member data if Discord or the owner asks. The logs are kept."""
        if requester not in ("discord_deleted_user", "owner"):
            return  # The whitelist, quarantine and payouts are kept against abuse.
        member_group = self.config._get_base_group(self.config.MEMBER)
        async with member_group.all() as members_data:
            for guild_id in list(members_data):
                members_data[guild_id].pop(str(user_id), None)
                if not members_data[guild_id]:
                    del members_data[guild_id]

    async def red_get_data_for_user(self, *, user_id: int) -> dict[str, BytesIO]:
        """Get the user's member data in each guild."""
        data = {
            guild_id: members[user_id]
            for guild_id, members in (await self.config.all_members()).items()
            if user_id in members
        }
        if not data:
            return {}
        file = BytesIO(str({Config.MEMBER: data}).encode(encoding="utf-8"))
        return {f"{self.qualified_name}.json": file}

    async def get_member_level(self, member: discord.Member) -> Levels:
        if member == member.guild.me:
            return Levels.ME
        if member == member.guild.owner:
            return Levels.OWNER
        if (
            member.id in self.bot.owner_ids
            and await self.config.guild(member.guild).allow_bot_owners()
        ):
            return Levels.EXTRA_OWNER
        level = await self.config.member(member).level()
        if level == "EXTRA_OWNER":
            return Levels.EXTRA_OWNER
        if level == "TRUSTED_ADMIN":
            return Levels.TRUSTED_ADMIN
        if member.bot:
            return Levels.BOT
        if member.guild_permissions.administrator or await self.bot.is_admin(member):
            return Levels.ADMIN
        if member.guild_permissions.manage_messages or await self.bot.is_mod(member):
            return Levels.MODERATOR
        if dt.datetime.now(
            tz=dt.timezone.utc,
        ) - member.joined_at >= dt.timedelta(days=7):
            return Levels.MEMBER
        return Levels.NEW

    async def is_owner_or_higher(self, member: discord.Member) -> bool:
        return (await self.get_member_level(member)).value <= Levels.OWNER.value

    async def is_extra_owner_or_higher(self, member: discord.Member) -> bool:
        return (await self.get_member_level(member)).value <= Levels.EXTRA_OWNER.value

    async def is_trusted_admin_or_higher(self, member: discord.Member) -> bool:
        return (await self.get_member_level(member)).value <= Levels.TRUSTED_ADMIN.value

    def is_trusted_admin_or_higher_level(self):
        async def predicate(ctx: commands.Context) -> bool:
            cog = ctx.bot.get_cog("Security")
            if not await cog.is_trusted_admin_or_higher(ctx.author):
                if ctx.invoked_with == ctx.command.name:
                    await cog.send_modlog(
                        action="notify",
                        member=ctx.author,
                        issued_by=None,
                        reason=_("Tried to bypass the trusted admin or higher check."),
                        logs=[
                            _(
                                "{author.mention} (`{author}`) tried to bypass the check of the `{command}` command.",
                            ).format(author=ctx.author, command=ctx.command.qualified_name),
                        ],
                        trigger_messages=[ctx.message],
                        context_message=ctx.message,
                    )
                return False
            return True

        callback = self.callback if isinstance(self, commands.HybridCommand) else self

        @functools.wraps(callback)
        async def new_func(self, ctx: commands.Context, *args, **kwargs):
            if not await predicate(ctx):
                raise commands.UserFeedbackCheckFailure(_("Don't try to bypass the checks!"))
            return await callback(self, ctx, *args, **kwargs)

        if isinstance(self, commands.HybridCommand):
            self.callback = new_func
            final = self
        else:
            final = new_func
        return commands.check(predicate)(final)

    async def is_admin_or_higher(self, member: discord.Member) -> bool:
        return (await self.get_member_level(member)).value <= Levels.ADMIN.value

    async def is_moderator_or_higher(self, member: discord.Member) -> bool:
        return (await self.get_member_level(member)).value <= Levels.MODERATOR.value

    async def get_member_emoji(self, member: discord.Member) -> str:
        level = await self.get_member_level(member)
        return MemberEmojis[level.name].value

    async def get_health_score(
        self,
        guild: discord.Guild,
    ) -> tuple[int, list[tuple[Module, tuple[str, str, str]]]]:
        """Compute the security health score of a guild."""
        weights = {"✅": 1.0, "⚠️": 0.5, "❌": 0.0}
        counted: list[tuple[Module, tuple[str, str, str]]] = []
        total = 0.0
        for module in self.modules.values():
            status = await module.get_status(guild)
            if status[0] not in weights:
                continue
            counted.append((module, status))
            total += weights[status[0]]
        score = round(total / len(counted) * 100) if counted else 100
        return score, counted

    def get_health_score_file(self, score: int, grade: str) -> discord.File:
        """Generate a red-to-green gauge image for the given health score."""
        color_stops = [
            (237, 66, 69),  # red
            (250, 166, 26),  # orange
            (87, 242, 135),  # green
        ]
        segments = len(color_stops) - 1
        seg = min(int(score / 100 * segments), segments - 1)
        ratio = (score / 100 * segments) - seg
        start, end = color_stops[seg], color_stops[seg + 1]
        color = tuple(int(start[i] + (end[i] - start[i]) * ratio) for i in range(3))

        width, bar_height, label_height = 500, 90, 40
        height = bar_height + label_height
        padding = 6
        image: Image.Image = Image.new("RGBA", (width, height), color=0)
        draw = ImageDraw.Draw(image)
        draw.rounded_rectangle(
            (0, 0, width - 1, bar_height - 1),
            radius=bar_height // 2,
            fill=(47, 49, 54, 255),
        )
        bar_width = int((width - padding * 2) * (score / 100))
        if bar_width > 0:
            draw.rounded_rectangle(
                (
                    padding,
                    padding,
                    padding + max(bar_width, bar_height - padding * 2),
                    bar_height - padding,
                ),
                radius=(bar_height - padding * 2) // 2,
                fill=(*color, 255),
            )
        try:
            score_font = ImageFont.load_default(size=42)
            label_font = ImageFont.load_default(size=26)
        except TypeError:
            score_font = label_font = ImageFont.load_default()

        text = f"{score}% - Grade {grade}"
        bbox = draw.textbbox((0, 0), text, font=score_font)
        text_x = (width - (bbox[2] - bbox[0])) / 2 - bbox[0]
        text_y = (bar_height - (bbox[3] - bbox[1])) / 2 - bbox[1]
        draw.text((text_x + 1, text_y + 1), text, font=score_font, fill=(0, 0, 0, 120))
        draw.text((text_x, text_y), text, font=score_font, fill=(255, 255, 255, 255))

        label = _("Security Health Score")
        bbox = draw.textbbox((0, 0), label, font=label_font)
        label_x = (width - (bbox[2] - bbox[0])) / 2 - bbox[0]
        label_y = bar_height + (label_height - (bbox[3] - bbox[1])) / 2 - bbox[1]
        draw.text(
            (label_x, label_y),
            label,
            font=label_font,
            fill=(241, 196, 15, 255),
        )  # Discord gold

        buffer = BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        return discord.File(buffer, filename="health_score.png")

    async def is_whitelisted(
        self,
        _object: OBJECT_TYPING,
        whitelist_type: str,
    ) -> bool:
        if (
            _whitelist_type := next(
                (item for item in WHITELIST_TYPES if item["value"] == whitelist_type),
            )
        ) is None:
            raise ValueError("Invalid whitelist type: `{whitelist_type}`.")
        _type = _object.__class__ if not isinstance(_object, discord.Object) else _object.type
        if (
            _type
            in (discord.TextChannel, discord.VoiceChannel, discord.ForumChannel, discord.Thread)
            and not _whitelist_type["channels"]
        ) or (_type is discord.CategoryChannel and not _whitelist_type["categories"]):
            raise ValueError(
                f"Whitelist type `{whitelist_type}` is not applicable to {_object.__class__.__name__}.",
            )
        if _type is discord.Member:
            if await self.is_trusted_admin_or_higher(_object):
                return True
            if _whitelist_type["staff_allowed"] and await self.is_moderator_or_higher(_object):
                return True
            if _object.top_role >= _object.guild.me.top_role:
                return True
            return await self.config.member(_object).whitelist.get_raw(whitelist_type) or any(
                [await self.is_whitelisted(role, whitelist_type) for role in _object.roles],
            )
        if _type is discord.Role:
            return await self.config.role(_object).whitelist.get_raw(whitelist_type)
        if _type in (discord.TextChannel, discord.VoiceChannel, discord.ForumChannel):
            return await self.config.channel(_object).whitelist.get_raw(whitelist_type) or (
                getattr(_object, "category", None) is not None
                and await self.is_whitelisted(_object.category, whitelist_type)
            )
        if _type is discord.CategoryChannel:
            return await self.config.channel(_object).whitelist.get_raw(whitelist_type)
        if _type is discord.Thread:
            return getattr(_object, "parent", None) is not None and await self.is_whitelisted(
                _object.parent,
                whitelist_type,
            )
        if _type is discord.Webhook:
            return await self.config.custom("webhook", _object.id).whitelist.get_raw(
                whitelist_type,
            ) or (
                getattr(_object, "channel", None) is not None
                and await self.is_whitelisted(_object.channel, whitelist_type)
            )
        return None

    async def is_message_whitelisted(
        self,
        message: discord.Message,
        whitelist_type: str,
    ) -> bool:
        return (
            await self.is_whitelisted(message.author, whitelist_type)
            or await self.is_whitelisted(message.channel, whitelist_type)
            or (
                message.webhook_id is not None
                and await self.is_whitelisted(
                    discord.Object(message.webhook_id, type=discord.Webhook),
                    whitelist_type,
                )
            )
        )

    async def is_quarantined(self, member: discord.Member) -> bool:
        return await self.config.member(member).quarantined()

    async def cleanup_task(self) -> None:
        for guild in self.bot.guilds:
            if await self.config.guild(guild).recovery_key() is None:
                continue
            if (current_owner_id := await self.config.guild(guild).current_owner_id()) is None:
                await self.config.guild(guild).current_owner_id.set(guild.owner.id)
            elif guild.owner.id != current_owner_id:
                await self.config.guild(guild).current_owner_id.set(guild.owner.id)
                await self.config.member(guild.owner).level.clear()
                await self.config.member(guild.owner).whitelist.clear()
                embed: discord.Embed = discord.Embed(
                    title=_("👑 New server owner detected! 👑"),
                    description=_(
                        "You're the new owner of **{guild.name}**! You are now considered the main owner of this server and can manage settings and Extra Owners.\n\n"
                        "Security was already configured there, you should **check its settings to ensure everything is set up correctly**, by executing the `{prefix}security` command.\n"
                        "Furthermore, you must **regenerate the recovery key**, as the previous owner had access to it and in case you lose your account.",
                    ).format(
                        guild=guild,
                        prefix=(await self.bot.get_valid_prefixes(guild))[-1],
                    ),
                    color=discord.Color.red(),
                    timestamp=dt.datetime.now(tz=dt.timezone.utc),
                )
                embed.set_author(
                    name=guild.owner.display_name,
                    icon_url=get_non_animated_asset(guild.owner.display_avatar),
                )
                embed.set_thumbnail(url=get_non_animated_asset(guild.icon))
                embed.set_footer(text=guild.name, icon_url=get_non_animated_asset(guild.icon))
                try:
                    await guild.owner.send(embed=embed)
                except discord.HTTPException:
                    pass
            member_configs = await self.config.all_members(guild)
            for member_id, member_config in member_configs.items():
                if member_config["level"] is not None or any(member_config["whitelist"].values()):
                    if guild.get_member(member_id) is None:
                        try:
                            await guild.fetch_member(member_id)
                        except discord.NotFound:
                            await self.config.member_from_ids(guild.id, member_id).level.clear()
                            await self.config.member_from_ids(guild.id, member_id).whitelist.clear()
                        except discord.HTTPException:
                            pass
            if protected_role_ids := await self.config.guild(
                guild,
            ).modules.protected_roles.protected_roles():
                for role_id in protected_role_ids:
                    if guild.get_role(int(role_id)) is None:
                        try:
                            await guild.fetch_role(int(role_id))
                        except discord.NotFound:
                            await self.config.guild(
                                guild,
                            ).modules.protected_roles.protected_roles.clear_raw(role_id)
                        except discord.HTTPException:
                            pass

    @commands.Cog.listener()
    async def on_role_delete(self, role: discord.Role) -> None:
        await self.config.role(role).clear()

    @commands.Cog.listener()
    async def on_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        await self.config.channel(channel).clear()

    async def quarantine_member(
        self,
        member: discord.Member,
        issued_by: discord.Member | None = None,
        reason: str | None = None,
        logs: list[str] | None = None,
        trigger_messages: list[discord.Message] | None = None,
        image_file: discord.File | None = None,
        current_ctx: commands.Context | None = None,
        context_message: discord.Message | None = None,
    ) -> None:
        if trigger_messages is None:
            trigger_messages = []
        member_config = await self.config.member(member).all()
        if member_config["quarantined"]:
            raise RuntimeError(_("This member is already quarantined."))
        if await self.is_trusted_admin_or_higher(member):
            raise RuntimeError(_("You can't quarantine a trusted admin or higher."))
        if member.top_role >= member.guild.me.top_role:
            raise RuntimeError(
                _(
                    "This member is immune to quarantine because they are higher or equal than me in the role hierarchy.",
                ),
            )
        if not member.guild.me.guild_permissions.manage_roles:
            raise RuntimeError(_("I don't have permission to manage roles in this guild."))
        if current_ctx is not None:
            embed: discord.Embed = discord.Embed(
                title=_("Confirm Quarantine"),
                description=_("Are you sure you want to quarantine {member.mention}?").format(
                    member=member,
                ),
                color=Colors.QUARANTINE.value,
            )
            if not await CogsUtils.ConfirmationAsk(
                current_ctx,
                embed=embed,
            ):
                return
        member_config["quarantined"] = True
        member_emoji = await self.get_member_emoji(member)
        audit_log_reason = (
            "Automated quarantine with Security."
            if issued_by is None
            else f"Quarantine issued by {issued_by.display_name} ({issued_by.id}) with Security."
        )
        try:
            quarantine_role: discord.Role = await self.create_or_update_quarantine_role(
                guild=member.guild,
            )
            try:
                unassignable_roles = [role for role in member.roles if not role.is_assignable()]
                if (
                    integration_role := next(
                        (role for role in member.roles if role.is_bot_managed()),
                        None,
                    )
                ) is not None:
                    member_config["integration_role_permissions_before_quarantine"] = (
                        integration_role.permissions.value
                    )
                    await integration_role.edit(
                        permissions=discord.Permissions.none(),
                        reason=audit_log_reason,
                    )
                member_config["roles_before_quarantine"] = [
                    role.id for role in member.roles if role.is_assignable()
                ]
                await member.edit(
                    roles=[quarantine_role] + unassignable_roles,
                    reason=audit_log_reason,
                )
            except discord.HTTPException as e:
                raise RuntimeError(
                    _("Failed to quarantine {member.mention}: {error}").format(
                        member=member,
                        error=str(e),
                    ),
                )
        except RuntimeError:
            raise
        else:
            await self.config.member(member).set(member_config)
        finally:
            await self.send_modlog(
                action="quarantine",
                member=member,
                issued_by=issued_by,
                reason=reason,
                logs=logs,
                trigger_messages=trigger_messages,
                image_file=image_file,
                context_message=context_message or (current_ctx.message if current_ctx else None),
                current_ctx=current_ctx,
                member_emoji=member_emoji,
            )

    async def unquarantine_member(
        self,
        member: discord.Member,
        issued_by: discord.Member | None = None,
        reason: str | None = None,
        logs: list[str] | None = None,
        trigger_messages: list[discord.Message] | None = None,
        image_file: discord.File | None = None,
        context_message: discord.Message | None = None,
        current_ctx: commands.Context | None = None,
    ) -> None:
        if trigger_messages is None:
            trigger_messages = []
        member_config = await self.config.member(member).all()
        if not member_config["quarantined"]:
            raise RuntimeError(_("This member is not quarantined."))
        if not member.guild.me.guild_permissions.manage_roles:
            raise RuntimeError(_("I don't have permission to manage roles in this guild."))
        if current_ctx is not None:
            embed: discord.Embed = discord.Embed(
                title=_("Confirm Unquarantine"),
                description=_("Are you sure you want to unquarantine {member.mention}?").format(
                    member=member,
                ),
                color=Colors.QUARANTINE.value,
            )
            if not await CogsUtils.ConfirmationAsk(
                current_ctx,
                embed=embed,
            ):
                return
        member_config["quarantined"] = False
        audit_log_reason = (
            "Automated unquarantine with Security."
            if issued_by is None
            else f"Unquarantine issued by {issued_by.display_name} ({issued_by.id}) with Security."
        )
        try:
            roles_to_assign = [
                role
                for role_id in member_config["roles_before_quarantine"]
                if (role := member.guild.get_role(role_id)) is not None
            ]
            unassignable_roles = [role for role in member.roles if not role.is_assignable()]
            await member.edit(
                roles=roles_to_assign + unassignable_roles,
                reason=audit_log_reason,
            )
            member_config["roles_before_quarantine"] = []
            if (
                integration_role_permissions := member_config.get(
                    "integration_role_permissions_before_quarantine",
                )
            ) is not None:
                integration_role = next(
                    (role for role in member.roles if role.is_bot_managed()),
                    None,
                )
                if integration_role is not None:
                    await integration_role.edit(
                        permissions=discord.Permissions(integration_role_permissions),
                        reason=audit_log_reason,
                    )
                member_config["integration_role_permissions_before_quarantine"] = None
        except discord.HTTPException as e:
            raise RuntimeError(
                _("Failed to unquarantine {member.mention}: {error}").format(
                    member=member,
                    error=str(e),
                ),
            )
        await self.config.member(member).set(member_config)
        await self.send_modlog(
            action="unquarantine",
            member=member,
            issued_by=issued_by,
            reason=reason,
            logs=logs,
            trigger_messages=trigger_messages,
            image_file=image_file,
            context_message=context_message or (current_ctx.message if current_ctx else None),
            current_ctx=current_ctx,
        )

    async def record_weekly_stat(self, guild: discord.Guild, category: str) -> None:
        async with self.config.guild(guild).weekly_stats() as weekly_stats:
            weekly_stats[category] = weekly_stats.get(category, 0) + 1

    async def send_weekly_digest(self, guild: discord.Guild) -> None:
        weekly_stats: dict[str, int] = await self.config.guild(guild).weekly_stats()
        stat_labels: dict[str, str] = {
            "quarantine": _("Quarantines"),
            "unquarantine": _("Unquarantines"),
            "timeout": _("Timeouts"),
            "untimeout": _("Untimeouts"),
            "mute": _("Mutes"),
            "unmute": _("Unmutes"),
            "kick": _("Kicks"),
            "ban": _("Bans"),
            "notify": _("Detections"),
            "report": _("Reports"),
        }
        embed: discord.Embed = discord.Embed(
            title=_("Weekly Security Digest {emoji}").format(emoji=Emojis.WEEKLY_DIGEST.value),
            color=Colors.WEEKLY_DIGEST.value,
            timestamp=dt.datetime.now(tz=dt.timezone.utc),
        )
        if weekly_stats:
            embed.description = "\n".join(
                f"- **{stat_labels.get(category, category.replace('_', ' ').title())}:** {count}"
                for category, count in sorted(
                    weekly_stats.items(),
                    key=lambda item: item[1],
                    reverse=True,
                )
            )
        else:
            embed.description = _("No moderation activity was recorded this week.")
        embed.set_footer(text=guild.name, icon_url=get_non_animated_asset(guild.icon))
        try:
            await self.send_in_modlog_channel(guild, embed=embed)
        except discord.HTTPException:
            pass
        await self.config.guild(guild).weekly_stats.clear()

    async def check_weekly_digest(self) -> None:
        now_timestamp = int(dt.datetime.now(tz=dt.timezone.utc).timestamp())
        for guild_id in await self.config.all_guilds():
            if (guild := self.bot.get_guild(guild_id)) is None:
                continue
            config = await self.config.guild(guild).all()
            if not config["weekly_digest_enabled"]:
                continue
            if (next_timestamp := config["weekly_digest_next_timestamp"]) is None:
                await self.config.guild(guild).weekly_digest_next_timestamp.set(
                    get_next_monday_timestamp(),
                )
                continue
            if now_timestamp < next_timestamp:
                continue
            await self.send_weekly_digest(guild)
            await self.config.guild(guild).weekly_digest_next_timestamp.set(
                get_next_monday_timestamp(),
            )

    async def get_modlog_embed(
        self,
        action: typing.Literal[
            "quarantine",
            "unquarantine",
            "timeout",
            "untimeout",
            "mute",
            "unmute",
            "kick",
            "ban",
            "notify",
        ],
        member: discord.Member,
        issued_by: discord.Member | None = None,
        reason: str | None = None,
        logs: list[str] | None = None,
        duration: dt.timedelta | None = None,
        member_emoji: str | None = None,  # Because quarantining changes the status.
    ) -> discord.Embed:
        embed: discord.Embed = discord.Embed(
            title={
                "quarantine": _("{member.display_name} has been quarantined! {emoji}").format(
                    emoji=Emojis.QUARANTINE.value,
                    member=member,
                ),
                "unquarantine": _("{member.display_name} has been unquarantined! {emoji}").format(
                    emoji=Emojis.UNQUARANTINE.value,
                    member=member,
                ),
                "timeout": _(
                    "{member.display_name} has been timed out for {duration}! {emoji}",
                ).format(
                    emoji=Emojis.TIMEOUT.value,
                    member=member,
                    duration=CogsUtils.get_interval_string(duration),
                ),
                "untimeout": _("{member.display_name} has been untimed out! {emoji}").format(
                    emoji=Emojis.TIMEOUT.value,
                    member=member,
                ),
                "mute": _("{member.display_name} has been muted for {duration}! {emoji}").format(
                    emoji=Emojis.MUTE.value,
                    member=member,
                    duration=CogsUtils.get_interval_string(duration),
                ),
                "unmute": _("{member.display_name} has been unmuted! {emoji}").format(
                    emoji=Emojis.MUTE.value,
                    member=member,
                ),
                "kick": _("{member.display_name} has been kicked! {emoji}").format(
                    emoji=Emojis.KICK.value,
                    member=member,
                ),
                "ban": _("{member.display_name} has been banned! {emoji}").format(
                    emoji=Emojis.BAN.value,
                    member=member,
                ),
                "notify": _("{member.display_name} has been detected! {emoji}").format(
                    emoji=Emojis.NOTIFY.value,
                    member=member,
                ),
            }[action],
            color=(
                Colors.UNQUARANTINE.value
                if action == "unquarantine"
                else getattr(Colors, action.upper().removeprefix("UN")).value
            ),
            timestamp=dt.datetime.now(tz=dt.timezone.utc),
        )
        embed.set_thumbnail(url=member.display_avatar)
        embed.set_footer(text=member.guild.name, icon_url=get_non_animated_asset(member.guild.icon))
        description = _("{emoji} **Member:** {member.mention} (`{member}`) {member_emoji}").format(
            emoji=Emojis.MEMBER.value,
            member=member,
            member_emoji=member_emoji or await self.get_member_emoji(member),
        )
        if issued_by is not None:
            description += _(
                "\n{emoji} **Issued by:** {issued_by.mention} (`{issued_by}`) {issued_by_emoji}",
            ).format(
                emoji=Emojis.ISSUED_BY.value,
                issued_by=issued_by,
                issued_by_emoji=await self.get_member_emoji(issued_by),
            )
        description += _("\n{emoji} **Reason:** *{reason}*").format(
            emoji=Emojis.REASON.value,
            reason=reason or _("No reason provided."),
        )
        if logs:
            description += f"\n{Emojis.LOGS.value} **Logs:**\n" + "\n".join(
                f"- {log}" for log in logs
            )
        embed.description = description
        return embed

    async def send_in_modlog_channel(
        self,
        guild: discord.Guild,
        ping_role: bool = True,
        modlog_channel: discord.TextChannel = None,
        **kwargs,
    ) -> discord.Message:
        if modlog_channel is None:
            modlog_channel: discord.TextChannel = await self.create_modlog_channel(guild=guild)
        return await modlog_channel.send(
            (
                modlog_ping_role.mention
                if (
                    ping_role
                    and (modlog_ping_role_id := await self.config.guild(guild).modlog_ping_role())
                    is not None
                    and (modlog_ping_role := guild.get_role(modlog_ping_role_id)) is not None
                )
                else None
            ),
            allowed_mentions=discord.AllowedMentions(roles=True),
            **kwargs,
        )

    async def send_modlog(
        self,
        action: typing.Literal[
            "quarantine",
            "unquarantine",
            "timeout",
            "untimeout",
            "mute",
            "unmute",
            "kick",
            "ban",
            "notify",
        ],
        member: discord.Member,
        issued_by: discord.Member | None = None,
        reason: str | None = None,
        logs: list[str] | None = None,
        duration: dt.timedelta | None = None,
        trigger_messages: list[discord.Message] | None = None,
        image_file: discord.File | None = None,
        context_message: discord.Message | None = None,
        current_ctx: commands.Context | discord.Message | None = None,
        member_emoji: str | None = None,  # Because quarantining changes the status.
    ) -> None:
        if trigger_messages is None:
            trigger_messages = []
        if logs is None and trigger_messages:
            logs = [
                _("{member.mention} (`{member}`) sent {count} trigger message{s}.").format(
                    member=member,
                    count=len(trigger_messages),
                    s="" if len(trigger_messages) == 1 else "s",
                ),
            ]
        embed: discord.Embed = await self.get_modlog_embed(
            member=member,
            action=action,
            issued_by=issued_by,
            reason=reason,
            logs=logs,
            duration=duration,
            member_emoji=member_emoji,
        )
        modlog_channel: discord.TextChannel = await self.create_modlog_channel(guild=member.guild)
        if current_ctx is not None and current_ctx.channel != modlog_channel:
            await current_ctx.channel.send(embed=embed)
        files = [image_file] if image_file is not None else []
        if trigger_messages:
            raw_trigger_messages = [
                f"[{message.created_at.strftime('%Y-%m-%d %H:%M:%S')} (UTC)] #{message.channel.name}: {clean_backticks(message.content)}"
                for message in trigger_messages
            ]
            files.append(
                text_to_file(
                    "\n".join(raw_trigger_messages),
                    filename="auto_mod_trigger_messages.txt",
                ),
            )
            embed.description += _("\n{emoji} **Trigger Message{s}:**\n").format(
                emoji=Emojis.MESSAGE.value,
                s="" if len(trigger_messages) == 1 else "s",
            )
            to_include = [raw_trigger_messages[-1]]
            for message in reversed(raw_trigger_messages[:-1]):
                if len(embed.description) + 8 + sum(map(len, to_include)) + len(message) <= 4000:
                    to_include.insert(0, message)
            embed.description += box("\n".join(to_include))
        unaction = action in ("unquarantine", "untimeout", "unmute")
        include_actions = not unaction and action not in ("kick", "ban")
        view: ActionsView = ActionsView(self, member, context_message=context_message)
        await view.populate(
            include_actions=include_actions,
            action=action,
        )
        modlog_embed = embed.copy()
        if image_file is not None:
            modlog_embed.set_image(url=f"attachment://{image_file.filename}")
        view._message = await self.send_in_modlog_channel(
            member.guild,
            ping_role=not unaction,
            embed=modlog_embed,
            files=files,
            view=view,
        )
        self.views[view._message] = view
        if include_actions and duration is not None:
            self.tasks.append(
                asyncio.create_task(view.populate_again_after_duration(duration=duration)),
            )
        await modlog.create_case(
            bot=self.bot,
            guild=member.guild,
            created_at=dt.datetime.now(tz=dt.timezone.utc),
            action_type=action
            if action not in ("mute", "unmute")
            else f"s{action}",  # server mute/unmute
            user=member,
            moderator=issued_by,
        )
        await self.record_weekly_stat(member.guild, action)
        if issued_by is None and not member.bot and action != "notify":
            embed.title = {
                "quarantine": _("{member.display_name}, you have been quarantined! {emoji}").format(
                    emoji=Emojis.QUARANTINE.value,
                    member=member,
                ),
                "unquarantine": _(
                    "{member.display_name}, you have been unquarantined! {emoji}",
                ).format(emoji=Emojis.UNQUARANTINE.value, member=member),
                "timeout": _(
                    "{member.display_name}, you have been timed out for {duration}! {emoji}",
                ).format(
                    emoji=Emojis.TIMEOUT.value,
                    member=member,
                    duration=CogsUtils.get_interval_string(duration),
                ),
                "untimeout": _("{member.display_name}, you have been untimed out! {emoji}").format(
                    emoji=Emojis.TIMEOUT.value,
                    member=member,
                ),
                "mute": _(
                    "{member.display_name}, you have been muted for {duration}! {emoji}",
                ).format(
                    emoji=Emojis.MUTE.value,
                    member=member,
                    duration=CogsUtils.get_interval_string(duration),
                ),
                "unmute": _("{member.display_name}, you have been unmuted! {emoji}").format(
                    emoji=Emojis.MUTE.value,
                    member=member,
                ),
                "kick": _("{member.display_name}, you have been kicked! {emoji}").format(
                    emoji=Emojis.KICK.value,
                    member=member,
                ),
                "ban": _("{member.display_name}, you have been banned! {emoji}").format(
                    emoji=Emojis.BAN.value,
                    member=member,
                ),
                # "notify": _("{member.display_name}, you have been detected! {emoji}").format(
                #     emoji=Emojis.NOTIFY.value,
                #     member=member,
                # ),
            }[action]
            embed.description = embed.description.split("\n", maxsplit=1)[1]
            try:
                await member.send(
                    embed=embed,
                )
            except discord.HTTPException:
                pass

    async def create_or_update_quarantine_role(
        self,
        guild: discord.Guild,
        role_name: str = "Security Quarantine",
        color: discord.Color = Colors.QUARANTINE.value,
    ) -> discord.Role:
        if (
            (quarantine_role_id := await self.config.guild(guild).quarantine_role()) is None
            or (quarantine_role := guild.get_role(quarantine_role_id)) is None
            or not quarantine_role.is_assignable()
        ):
            try:
                quarantine_role = await guild.create_role(
                    name=role_name,
                    permissions=discord.Permissions.none(),
                    color=color,
                    reason="Creating the quarantine role used by Security.",
                )
                await quarantine_role.edit(
                    position=guild.me.top_role.position - 1,
                    reason="Setting the quarantine role position below the bot's top role.",
                )
                await self.config.guild(guild).quarantine_role.set(quarantine_role.id)
            except discord.HTTPException as e:
                raise RuntimeError(
                    _("Failed to create the quarantine role: {error}").format(error=str(e)),
                )
        elif quarantine_role._permissions:
            try:
                await quarantine_role.edit(
                    permissions=discord.Permissions.none(),
                    reason="Updating the quarantine role used by Security.",
                )
            except discord.HTTPException as e:
                raise RuntimeError(
                    _("Failed to update the quarantine role: {error}").format(error=str(e)),
                )
        for channel in guild.channels:
            if quarantine_role not in channel.overwrites:
                overwrites = {
                    "view_channel": False,
                    "create_instant_invite": False,
                    "create_public_threads": False,
                    "create_private_threads": False,
                    "send_messages_in_threads": False,
                }
                if not isinstance(channel, discord.ForumChannel):
                    overwrites.update(
                        {
                            "send_messages": False,
                            "read_message_history": False,
                            "add_reactions": False,
                            "embed_links": False,
                        },
                    )
                if isinstance(channel, (discord.VoiceChannel, discord.CategoryChannel)):
                    overwrites.update(
                        {
                            "connect": False,
                            "speak": False,
                            "stream": False,
                        },
                    )
                try:
                    await channel.set_permissions(
                        quarantine_role,
                        overwrite=discord.PermissionOverwrite(**overwrites),
                        reason="Updating the quarantine role overwrites in the channel used by Security.",
                    )
                except discord.HTTPException:
                    pass
        return quarantine_role

    async def create_modlog_channel(
        self,
        guild: discord.Guild,
        channel_name: str = "🛡️・security-modlog",
        channel_category: discord.CategoryChannel | None = None,
    ) -> discord.TextChannel:
        if (
            (modlog_channel_id := await self.config.guild(guild).modlog_channel()) is not None
            and (modlog_channel := guild.get_channel(modlog_channel_id)) is not None
            and modlog_channel.permissions_for(guild.me).view_channel
            and modlog_channel.permissions_for(guild.me).send_messages
        ):
            return modlog_channel
        try:
            modlog_channel = await guild.create_text_channel(
                name=channel_name,
                category=channel_category,
                topic=_("This channel is used for modlogs by Security."),
                overwrites={
                    guild.default_role: discord.PermissionOverwrite(view_channel=False),
                    guild.me: discord.PermissionOverwrite(
                        view_channel=True,
                        send_messages=True,
                        embed_links=True,
                        attach_files=True,
                    ),
                },
                reason="Creating the modlog channel used by Security.",
            )
            await self.config.guild(guild).modlog_channel.set(modlog_channel.id)
            return modlog_channel
        except discord.HTTPException as e:
            raise RuntimeError(
                _("Failed to create the modlog channel: {error}").format(error=str(e)),
            )

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member) -> None:
        if await self.is_quarantined(member):
            await self.config.member(member).quarantined.set(
                False,
            )  # Reset quarantine status to allow re-quarantine.
            await self.quarantine_member(
                member,
                reason=_("Member joined while already quarantined."),
                logs=[
                    _(
                        "Member {member.mention} (`{member}`) was quarantined before leaving the server.",
                    ).format(
                        member=member,
                    ),
                    _(
                        "{member.mention} (`{member}`) has joined again while already quarantined.",
                    ).format(
                        member=member,
                    ),
                ],
            )

    @commands.Cog.listener()
    async def on_audit_log_entry_create(self, entry: discord.AuditLogEntry) -> None:
        if entry.action != discord.AuditLogAction.member_role_update:
            return
        if entry.user is None:
            return
        if isinstance(entry.target, discord.Member):
            member = entry.target
        else:
            try:
                member = await self.bot.get_or_fetch_member(entry.guild, entry.target.id)
            except discord.HTTPException:
                return
        if not await self.is_quarantined(member):
            return
        if isinstance(entry.user, discord.Member):
            moderator = entry.user
        else:
            try:
                moderator = await self.bot.get_or_fetch_member(entry.guild, entry.user.id)
            except discord.HTTPException:
                return
        if await self.is_whitelisted(moderator, "quarantine"):
            return
        try:
            await member.edit(
                roles=[role for role in member.roles if role not in entry.after.roles]
                + entry.before.roles,
                reason="Reverting role changes made on a quarantined member.",
            )
        except discord.HTTPException:
            return
        try:
            await self.quarantine_member(
                moderator,
                reason=_("Tried to edit roles of a quarantined member."),
                logs=[
                    _(
                        "Member {member.mention} (`{member}`) tried to {action} to/from the quarantined member {quarantined_member.mention} (`{quarantined_member.id}`).",
                    ).format(
                        member=moderator,
                        quarantined_member=member,
                        action=humanize_list(
                            (
                                [
                                    _("add the role{s} {roles}").format(
                                        roles=humanize_list(
                                            [
                                                f"{role.mention} (`{role}`)"
                                                for role in entry.after.roles
                                            ],
                                        ),
                                        s="" if len(entry.after.roles) == 1 else "s",
                                    ),
                                ]
                                if entry.after.roles
                                else []
                            )
                            + (
                                [
                                    _("remove the role{s} {roles}").format(
                                        roles=humanize_list(
                                            [
                                                f"{role.mention} (`{role}`)"
                                                for role in entry.before.roles
                                            ],
                                        ),
                                        s="" if len(entry.before.roles) == 1 else "s",
                                    ),
                                ]
                                if entry.before.roles
                                else []
                            ),
                        ),
                    ),
                ],
            )
        except RuntimeError:
            pass

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel: discord.abc.GuildChannel) -> None:
        if (
            quarantine_role_id := await self.config.guild(channel.guild).quarantine_role()
        ) is None or channel.guild.get_role(quarantine_role_id) is None:
            return
        await self.create_or_update_quarantine_role(channel.guild)

    @commands.Cog.listener("on_audit_log_entry_create")
    async def on_me_entry(
        self,
        entry: discord.AuditLogEntry,
    ) -> None:  # Handle commands to find the right responsible of an action.
        if entry.user != entry.guild.me:
            return
        if entry.action not in (
            discord.AuditLogAction.kick,
            discord.AuditLogAction.ban,
            discord.AuditLogAction.member_role_update,
        ):
            return
        if entry.reason is None or not entry.reason.startswith("Action requested by"):
            return
        try:
            member_id = int(entry.reason.split("ID ")[1].split(")")[0])
        except (ValueError, IndexError):
            return
        member = entry.guild.get_member(member_id)
        if member is None:
            try:
                member = await entry.guild.fetch_member(member_id)
            except discord.HTTPException:
                return
        entry.user = member  # Set the user to the member who requested the action.
        for key, module in self.modules.items():
            if key != "logging" and hasattr(module, "on_audit_log_entry_create"):
                await module.on_audit_log_entry_create(entry)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild) -> None:
        if await self.config.guild(guild).recovery_key() is None:
            return
        embed: discord.Embed = discord.Embed(
            title=_("⚠️ I left or was kicked from {guild.name}! ⚠️").format(guild=guild),
            description=_(
                "**The Security system can't function properly without me! If you're not responsible for this, you must check what is happening in your server IMMEDIATELY!**",
            ),
            color=discord.Color.red(),
            timestamp=dt.datetime.now(tz=dt.timezone.utc),
        )
        embed.set_thumbnail(url=get_non_animated_asset(guild.icon))
        embed.set_footer(
            text=guild.name,
            icon_url=get_non_animated_asset(guild.icon),
        )
        try:
            await guild.owner.send(embed=embed)
        except discord.HTTPException:
            pass
        for member_id, data in (await self.config.all_members(guild)).items():
            if data.get("level") is None:
                continue
            if (user := await get_or_fetch_member_or_user(self.bot, guild, member_id)) is None:
                continue
            try:
                await user.send(embed=embed)
            except discord.HTTPException:
                pass

    @is_trusted_admin_or_higher_level
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    @commands.hybrid_command(aliases=["q"])
    async def quarantine(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        reason: commands.Range[str, 1, 1000] = None,
    ) -> None:
        """Quarantine a member."""
        try:
            await self.quarantine_member(
                member=member,
                issued_by=ctx.author,
                reason=reason,
                current_ctx=ctx,
            )
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_trusted_admin_or_higher_level
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    @commands.hybrid_command(aliases=["uq"])
    async def unquarantine(
        self,
        ctx: commands.Context,
        member: discord.Member,
        *,
        reason: commands.Range[str, 1, 1000] = None,
    ) -> None:
        """Unquarantine a member."""
        try:
            await self.unquarantine_member(
                member=member,
                issued_by=ctx.author,
                reason=reason,
                current_ctx=ctx,
            )
        except RuntimeError as e:
            raise commands.UserFeedbackCheckFailure(str(e))

    @is_trusted_admin_or_higher_level
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    @commands.hybrid_command(aliases=["swl"])
    async def swhitelist(
        self,
        ctx: commands.Context,
        _object: ObjectConverter,
        duration: typing.Optional[DurationConverter] = None,  # noqa: UP045
        whitelist_types: commands.Greedy[WhitelistTypeConverter] = None,
    ) -> None:
        """Whitelist a member, role, text channel, voice channel, category channel, or webhook from Security."""
        if whitelist_types is None:
            whitelist_types = []
        if isinstance(_object, discord.Member) and await self.is_trusted_admin_or_higher(_object):
            raise commands.UserFeedbackCheckFailure(
                _(
                    "You can't whitelist a trusted admin or higher, they are already fully whitelisted from Security.",
                ),
            )
        view: WhitelistView = WhitelistView(self)
        await view.start(ctx, _object, duration=duration)
        if whitelist_types:
            for whitelist_type in view.whitelist:
                view.whitelist[whitelist_type] = whitelist_type in whitelist_types
            await view.save.callback(None)

    @is_trusted_admin_or_higher_level
    @commands.guild_only()
    @commands.bot_has_guild_permissions(view_audit_log=True)
    @commands.bot_has_permissions(embed_links=True)
    @commands.hybrid_command()
    async def lastactions(
        self,
        ctx: commands.Context,
        member: discord.Member | discord.User | None = None,
        action: AuditLogActionConverter | None = None,
    ) -> None:
        """View the last audit log entries for the server or a member/user."""
        audit_log_entries = list(
            reversed(
                [
                    entry
                    async for entry in ctx.guild.audit_logs(
                        limit=100,
                        user=member if member is not None else discord.utils.MISSING,
                        action=action if action is not None else discord.utils.MISSING,
                    )
                ],
            ),
        )
        if member is not None:
            params = {"target_id": member.id}
            if action is not None:
                params["action_type"] = action.value
            # if audit_log_entries:
            #     params["after"] = audit_log_entries[0].id
            # else:
            params["limit"] = 100
            data = await ctx.bot.http.request(
                discord.http.Route(
                    "GET",
                    "/guilds/{guild.id}/audit-logs",
                    guild=ctx.guild,
                ),
                params=params,
            )
            raw_entries, state = data.get("audit_log_entries", []), ctx.guild._state
            users = (discord.User(data=raw_user, state=state) for raw_user in data.get("users", []))
            user_map = {user.id: user for user in users}
            integrations = (
                discord.PartialIntegration(data=raw_i, guild=self)
                for raw_i in data.get("integrations", [])
            )
            integration_map = {integration.id: integration for integration in integrations}
            app_commands = (
                discord.app_commands.AppCommand(data=raw_cmd, state=state)
                for raw_cmd in data.get("application_commands", [])
            )
            app_command_map = {app_command.id: app_command for app_command in app_commands}
            automod_rules = (
                discord.AutoModRule(data=raw_rule, guild=self, state=state)
                for raw_rule in data.get("auto_moderation_rules", [])
            )
            automod_rule_map = {rule.id: rule for rule in automod_rules}
            webhooks = (
                discord.Webhook.from_state(data=raw_webhook, state=state)
                for raw_webhook in data.get("webhooks", [])
            )
            webhook_map = {webhook.id: webhook for webhook in webhooks}
            audit_log_entries.extend(
                [
                    discord.AuditLogEntry(
                        data=raw_entry,
                        users=user_map,
                        integrations=integration_map,
                        app_commands=app_command_map,
                        automod_rules=automod_rule_map,
                        webhooks=webhook_map,
                        guild=ctx.guild,
                    )
                    for raw_entry in raw_entries
                    if (
                        raw_entry["action_type"] is not None
                        and (
                            not audit_log_entries
                            or discord.utils.snowflake_time(int(raw_entry["id"]))
                            > audit_log_entries[0].created_at
                        )
                    )
                ],
            )
            audit_log_entries.sort(key=lambda entry: entry.created_at)
        if not audit_log_entries:
            raise commands.UserFeedbackCheckFailure(_("No audit log entries found."))

        logging_module = self.modules["logging"]
        embeds: list[discord.Embed] = [
            await logging_module.get_embed(
                ctx.guild,
                event,
                entry.user,
                entry.target,
                reason=entry.reason,
                entry=entry,
            )
            for entry in audit_log_entries
            if (event := await logging_module.get_event(ctx.guild, entry.action.name)) is not None
        ]
        await Menu(pages=embeds, page_start=-1).start(ctx)

    @is_trusted_admin_or_higher_level
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    @commands.hybrid_command()
    async def lastpayouts(
        self,
        ctx: commands.Context,
        leaderboard: typing.Literal["ileaderboard", "rleaderboard", "ilb", "rlb"] | None = None,
        sorted_by: typing.Literal["payout", "amount"] | None = "payout",
        issued_by: AnyOrMemberOrUserConverter | None = None,
        recipient: AnyOrMemberOrUserConverter | None = None,
    ) -> None:
        """View the last payouts for the server or a member/user."""
        if issued_by is None:
            payouts = [
                Payout(**payout, issued_by_id=member_id)
                for member_id, member_data in (
                    await self.config.all_members(guild=ctx.guild)
                ).items()
                for payout in member_data.get("payouts", [])
                if recipient is None or payout["recipient_id"] == recipient.id
            ]
            payouts.sort(key=lambda payout: payout.issued_at_timestamp)
        else:
            payouts = [
                Payout(**payout, issued_by_id=issued_by.id)
                for payout in await self.config.member_from_ids(
                    ctx.guild.id,
                    issued_by.id,
                ).payouts()
                if recipient is None or payout["recipient_id"] == recipient.id
            ]
        if not payouts:
            raise commands.UserFeedbackCheckFailure(_("No payouts found."))
        embed: discord.Embed = discord.Embed(
            title=_("Last Payouts ({number})").format(number=len(payouts)),
            color=Colors.DANK_POOL_PROTECTION.value,
            timestamp=dt.datetime.now(tz=dt.timezone.utc),
        )

        async def format_member_user(
            member_user: discord.Member | discord.User | int,
        ) -> str:
            if isinstance(member_user, int):
                return f"`{member_user}`"
            return f"{member_user.mention} (`{member_user}`)" + (
                f" {await self.get_member_emoji(member_user)}"
                if isinstance(member_user, discord.Member)
                else ""
            )

        constant_description = ""
        if leaderboard is None:
            if issued_by is not None:
                constant_description += _("**{emoji} Issued by:** {display}\n").format(
                    emoji=Emojis.ISSUED_BY.value,
                    display=await format_member_user(issued_by),
                )
                if recipient is None:
                    embed.set_thumbnail(url=get_non_animated_asset(issued_by.display_avatar))
            if recipient is not None:
                constant_description += _("**{emoji} Recipient:** {display}\n").format(
                    emoji=Emojis.MEMBER.value,
                    display=await format_member_user(recipient),
                )
                if issued_by is None:
                    embed.set_thumbnail(url=get_non_animated_asset(recipient.display_avatar))
            description = "\n\n".join(
                [
                    f"**{i}.** {discord.utils.format_dt(payout.issued_at, style='f')} ({discord.utils.format_dt(payout.issued_at, style='R')}) - **{payout.display_amount}**"
                    + (
                        _("\n- **Issued by:** {display}").format(
                            display=await format_member_user(payout_issued_by),
                        )
                        if issued_by is None
                        and (payout_issued_by := await payout.get_issued_by(ctx.bot, ctx.guild))
                        is not None
                        else ""
                    )
                    + (
                        _("\n- **Recipient:** {display}").format(
                            display=await format_member_user(payout_recipient),
                        )
                        if recipient is None
                        and (payout_recipient := await payout.get_recipient(ctx.bot, ctx.guild))
                        is not None
                        else ""
                    )
                    + _("\n- **Message:** {message_jump_url}").format(
                        message_jump_url=payout.get_jump_url(ctx.guild),
                    )
                    for i, payout in enumerate(payouts, start=1)
                ],
            )
        else:
            if leaderboard in ("ileaderboard", "ilb"):
                embed.title += _(" — Issuer Leaderboard")
                if sorted_by == "payout":
                    counter = Counter([payout.issued_by_id for payout in payouts])
                else:
                    mapping = {}
                    for payout in payouts:
                        if payout.item is not None:
                            continue
                        mapping.setdefault(payout.issued_by_id, 0)
                        mapping[payout.issued_by_id] += payout.quantity
                    counter = Counter(mapping)
            else:
                embed.title += _(" — Recipient Leaderboard")
                if sorted_by == "payout":
                    counter = Counter(
                        [
                            payout.recipient_id
                            for payout in payouts
                            if payout.recipient_id is not None
                        ],
                    )
                else:
                    mapping = {}
                    for payout in payouts:
                        if payout.recipient_id is None and payout.item is not None:
                            continue
                        mapping.setdefault(payout.recipient_id, 0)
                        mapping[payout.recipient_id] += payout.quantity
                    counter = Counter(mapping)
            constant_description += _("**🔢 Sorted by:** {sorted_by}\n").format(
                sorted_by=_("Payouts") if sorted_by == "payout" else _("Amount"),
            )
            description = "\n".join(
                [
                    _("**{i}.** {display} - **{total_payouts}** payout{s}").format(
                        i=i,
                        display=await format_member_user(
                            await get_or_fetch_member_or_user(ctx.bot, ctx.guild, member_id)
                            or member_id,
                        ),
                        total_payouts=format_amount(
                            total_payouts := (
                                amount
                                if sorted_by == "payout"
                                else len(
                                    [
                                        payout
                                        for payout in payouts
                                        if (
                                            payout.issued_by_id
                                            if leaderboard in ("ileaderboard", "ilb")
                                            else payout.recipient_id
                                        )
                                        == member_id
                                    ],
                                )
                            ),
                        ),
                        s="" if total_payouts == 1 else "s",
                    )
                    + _("\n- ⏣ {total_amount} & {total_items} item{s}").format(
                        total_amount=format_amount(
                            sum(
                                payout.quantity
                                for payout in payouts
                                if (
                                    payout.issued_by_id
                                    if leaderboard in ("ileaderboard", "ilb")
                                    else payout.recipient_id
                                )
                                == member_id
                                and payout.item is None
                            ),
                        ),
                        total_items=format_amount(
                            total_items := sum(
                                payout.quantity
                                for payout in payouts
                                if (
                                    payout.issued_by_id
                                    if leaderboard in ("ileaderboard", "ilb")
                                    else payout.recipient_id
                                )
                                == member_id
                                and payout.item is not None
                            ),
                        ),
                        s="" if total_items == 1 else "s",
                    )
                    for i, (member_id, amount) in enumerate(
                        counter.most_common(len(counter)),
                        start=1,
                    )
                ],
            )
        constant_description += _(
            "**{emoji} Total:** **⏣ {total_amount} & {total_items} item{s}**\n",
        ).format(
            emoji=Emojis.DANK_POOL_PROTECTION.value,
            total_amount=format_amount(
                sum(payout.quantity for payout in payouts if payout.item is None),
            ),
            total_items=format_amount(
                total_items := sum(
                    payout.quantity for payout in payouts if payout.item is not None
                ),
            ),
            s="" if total_items == 1 else "s",
        )
        embed.set_footer(text=ctx.guild.name, icon_url=get_non_animated_asset(ctx.guild.icon))
        embeds = []
        for page in pagify(description, page_length=3000 - len(constant_description) - 1):
            e = embed.copy()
            e.description = (constant_description + "\n" + page.strip()).strip()
            embeds.append(e)
        await Menu(pages=embeds, page_start=-1 if not leaderboard else 0).start(ctx)

    @is_trusted_admin_or_higher_level
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    @commands.hybrid_command()
    async def security(
        self,
        ctx: commands.Context,
        page: typing.Literal[
            "overview",
            "authority_members",
            "join_gate",
            "verification",
            "anti_raid",
            "auto_mod",
            "image_checking",
            "message_analysis",
            "reports",
            "logging",
            "anti_nuke",
            "protected_roles",
            "dank_pool_protection",
            "anti_impersonation",
            "unauthorized_text_channel_deletions",
            "lockdown",
            "sentinel_relay",
        ] = "overview",
    ) -> None:
        """Manage Security settings."""
        await SettingsView(self).start(ctx, page=page)

    async def send_recovery_key(
        self,
        guild: discord.Guild,
    ) -> None:
        raw_secret = secrets.token_bytes(20)
        recovery_key = base64.b32encode(raw_secret).decode("utf-8").replace("=", "")
        data = f"otpauth://totp/{guild.name} Security?secret={recovery_key}&issued_by={self.bot.user.name}"
        colors = [
            (0, 200, 100),  # Soft green
            (100, 100, 255),  # Light purple
            (255, 0, 255),  # Magenta
        ]
        qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H)
        qr.add_data(data)
        qr.make(fit=True)
        qr_img = qr.make_image(fill_color="black", back_color="white").convert("RGBA")
        width, height = qr_img.size
        gradient = Image.new("RGBA", (width, height), color=0)
        draw = ImageDraw.Draw(gradient)
        segments = len(colors) - 1
        for y in range(height):
            seg = int(y / height * segments)
            start = colors[seg]
            end = colors[seg + 1]
            ratio = (y - seg * height / segments) / (height / segments)
            r = int(start[0] + (end[0] - start[0]) * ratio)
            g = int(start[1] + (end[1] - start[1]) * ratio)
            b = int(start[2] + (end[2] - start[2]) * ratio)
            draw.line([(0, y), (width, y)], fill=(r, g, b, 255))
        qr_data = np.array(qr_img)
        mask = qr_data[:, :, 0] < 128  # black pixels mask
        result = Image.new("RGBA", qr_img.size, (255, 255, 255, 255))  # white background
        for y in range(height):
            for x in range(width):
                if mask[y, x]:
                    result.putpixel((x, y), gradient.getpixel((x, y)))
        buffer = BytesIO()
        result.save(buffer, format="PNG")
        buffer.seek(0)
        file = discord.File(buffer, filename="recovery_key.png")
        embed: discord.Embed = discord.Embed(
            title=_("Security Recovery Key"),
            description=_(
                "- Use [**Google Authenticator**](https://play.google.com/store/apps/details?id=com.google.android.apps.authenticator2) or a similar app to scan the QR code below.\n"
                "- This will allow you to recover access to Security in this server, as an Extra Owner.\n"
                "- **Keep this key safe**, as it is the only way to recover access to Security if you lose your account.\n"
                "- This key is only valid for this server and will not work in other servers, and won't give you Discord ownership.\n"
                "**Do not share this key with anyone else! Anyone could use it to gain full access to Security in this server!**",
            ),
            color=discord.Color.red(),
        )
        embed.add_field(
            name="\u200b",
            value=f"||`{recovery_key}`||",
        )
        embed.set_image(url="attachment://recovery_key.png")
        embed.set_footer(text=guild.name, icon_url=get_non_animated_asset(guild.icon))
        await guild.owner.send(
            embed=embed,
            file=file,
        )
        await self.config.guild(guild).recovery_key.set(recovery_key)

    @commands.dm_only()
    @commands.command()
    async def recoversecurityaccess(
        self,
        ctx: commands.Context,
        guild: discord.Guild,
        recovery_key_or_code: str,
    ) -> None:
        """Recover access to Security."""
        if (member := guild.get_member(ctx.author.id)) is None:
            raise commands.UserFeedbackCheckFailure(_("You are not a member of this server."))
        if await self.is_extra_owner_or_higher(member):
            raise commands.UserFeedbackCheckFailure(
                _(
                    "You already have access to Security as an Extra Owner or higher in this server.",
                ),
            )
        recovery_key = await self.config.guild(guild).recovery_key()
        if recovery_key is None:
            raise commands.UserFeedbackCheckFailure(
                _("This server does not have a recovery key set."),
            )
        if recovery_key_or_code != recovery_key and not onetimepass.valid_totp(
            recovery_key_or_code,
            secret=recovery_key,
        ):
            raise commands.UserFeedbackCheckFailure(
                _("The provided recovery key or code is invalid."),
            )
        await self.config.member(member).level.set(Levels.EXTRA_OWNER.value)
        if await self.is_quarantined(member):
            await self.unquarantine_member(
                member,
                issued_by=None,
                reason=_("Recovered access to Security."),
                current_ctx=ctx,
            )
        await ctx.send(
            _("✅ You have successfully recovered access to Security in **{guild.name}**.").format(
                guild=guild,
            ),
        )
