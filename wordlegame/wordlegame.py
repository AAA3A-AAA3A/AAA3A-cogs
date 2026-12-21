import io
import typing
from collections import defaultdict

import discord
from PIL import Image, ImageDraw, ImageFont

from AAA3A_utils import Cog
from redbot.core import Config, commands
from redbot.core.bot import Red
from redbot.core.data_manager import bundled_data_path
from redbot.core.i18n import Translator, cog_i18n

from .view import Lang, WordleGameView

# Credits:
# General repo credits.

_: Translator = Translator("WordleGame", __file__)


@cog_i18n(_)
class WordleGame(Cog):
    """Play a match of Wordle game, in multiple languages and lengths!"""

    def __init__(self, bot: Red) -> None:
        super().__init__(bot=bot)

        self.config: Config = Config.get_conf(
            self,
            identifier=205192943327321000143939875896557571750,
            force_registration=True,
        )
        self.config.register_member(
            wins=0,
            games=0,
            guess_distribution=[0] * 10,
        )

        self.words: dict[str, dict[int, list[str]]] = defaultdict(
            lambda: defaultdict(list),
        )
        self.dictionaries: dict[str, dict[int, list[str]]] = defaultdict(
            lambda: defaultdict(list),
        )
        self.font: ImageFont.FreeTypeFont = None

    async def cog_load(self) -> None:
        await super().cog_load()
        data_path = bundled_data_path(self)
        for lang in Lang:
            for dirname in ("words", "dictionaries"):
                with (data_path / dirname / f"{lang.value}.txt").open(
                    mode="rt",
                    encoding="utf-8",
                ) as file:
                    for word in file.read().split("\n"):
                        if word == "cancel":
                            continue
                        getattr(self, dirname)[lang.value][len(word)].append(word)
        self.font = ImageFont.truetype(str(data_path / "ClearSans-Bold.ttf"), 80)

    async def red_delete_data_for_user(self, *, requester: str, user_id: int) -> None:
        """Delete the user's stats in each guild."""
        member_group = self.config._get_base_group(self.config.MEMBER)
        async with member_group.all() as members_data:
            for guild_id in list(members_data):
                members_data[guild_id].pop(str(user_id), None)
                if not members_data[guild_id]:
                    del members_data[guild_id]

    async def red_get_data_for_user(self, *, user_id: int) -> dict[str, io.BytesIO]:
        """Get the user's stats in each guild."""
        data = {
            guild_id: members[user_id]
            for guild_id, members in (await self.config.all_members()).items()
            if user_id in members
        }
        if not data:
            return {}
        file = io.BytesIO(str({Config.MEMBER: data}).encode(encoding="utf-8"))
        return {f"{self.qualified_name}.json": file}

    @property
    def games(self) -> dict[discord.Message, WordleGameView]:
        return self.views

    async def generate_image(
        self,
        word: str,
        attempts: list[str] | None = None,
        max_attempts: int = 6,
    ) -> discord.File:
        if attempts is None:
            attempts = []
        length, size, between, border = len(word), 70, 10, 5
        image = Image.new(
            "RGB",
            (
                length * size + (length + 1) * between + 2 * border,
                max_attempts * size + (max_attempts + 1) * between + 2 * border,
            ),
            (255, 255, 255),
        )
        draw = ImageDraw.Draw(image)
        for i, attempt in enumerate(attempts):
            for j in range(length):
                letter = attempt[j]
                if letter == word[j]:
                    color = (106, 170, 100)  # Green
                elif any(letter == word[k] and attempt[k] != word[k] for k in range(length)):
                    color = (202, 180, 86)  # Yellow
                else:
                    color = (120, 124, 126)  # Grey
                draw.rectangle(
                    [
                        (
                            border + (j + 1) * between + j * size,
                            border + (i + 1) * between + i * size,
                        ),
                        (
                            border + (j + 1) * between + (j + 1) * size,
                            border + (i + 1) * between + (i + 1) * size,
                        ),
                    ],
                    fill=color,
                )
                s = self.font.getlength(letter.upper())
                draw.text(
                    (
                        border + (j + 1) * between + j * size + size // 2 - s // 2,
                        border + (i + 1) * between + i * size - size * 0.36,
                    ),
                    letter.upper(),
                    font=self.font,
                    fill=(255, 255, 255),
                )
        for i in range(max_attempts - len(attempts)):
            for j in range(length):
                draw.rectangle(
                    [
                        (
                            border + (j + 1) * between + j * size,
                            border + (len(attempts) + i + 1) * between + (len(attempts) + i) * size,
                        ),
                        (
                            border + (j + 1) * between + (j + 1) * size,
                            border
                            + (len(attempts) + i + 1) * between
                            + (len(attempts) + i + 1) * size,
                        ),
                    ],
                    outline=(211, 214, 218),
                    width=3,
                )
        buffer = io.BytesIO()
        image.save(buffer, "png")
        buffer.seek(0)
        return discord.File(buffer, filename="wordle.png")

    async def get_kwargs(
        self,
        ctx: commands.Context,
        lang: Lang,
        word: str,
        attempts: list[str] | None = None,
        max_attempts: int = 6,
    ) -> dict[
        typing.Literal["embed", "file", "allowed_mentions"],
        discord.Embed | discord.File | discord.AllowedMentions,
    ]:
        if attempts is None:
            attempts = []
        embed: discord.Embed = discord.Embed(
            title=_("{flag} Wordle Game - {attempts}/{max_attempts} attempts").format(
                flag=f":flag_{'gb' if lang is Lang.ENGLISH else lang.value}:",
                attempts=len(attempts),
                max_attempts=max_attempts,
            ),
            color=await ctx.embed_color(),
            timestamp=ctx.message.created_at,
        )
        embed.set_author(
            name=ctx.author.display_name,
            icon_url=ctx.author.display_avatar,
        )
        has_won, has_lost = word in attempts, len(attempts) == 6
        if has_won or has_lost:
            embed.add_field(
                name=_("You won!") if has_won else _("You lost!"),
                value=_("The word was: **{word}**.").format(word=word),
            )
        embed.set_footer(
            text=ctx.guild.name,
            icon_url=ctx.guild.icon,
        )
        file = await self.generate_image(word, attempts, max_attempts=max_attempts)
        embed.set_image(url="attachment://wordle.png")
        return {
            "embed": embed,
            "file": file,
            "allowed_mentions": discord.AllowedMentions(replied_user=False),
        }

    @commands.max_concurrency(1, commands.BucketType.member)
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True, attach_files=True)
    @commands.hybrid_command(aliases=["wordlegame"])
    async def wordle(
        self,
        ctx: commands.Context,
        lang: Lang | None = Lang.ENGLISH,
        length: commands.Range[int, 4, 11] | None = 5,
        max_attempts: commands.Range[int, 5, 10] | None = 6,
    ) -> None:
        """Play a match of Wordle game.

        You can find the rules of the game by clicking on the button after starting the game.
        Available languages: `en`, `fr`, `de`, `es`, `it`, `pt`, `nl`, `cs`, `el`, `id`, `ie`, `ph`, `pl`, `ua`, `ru`, `sv` and `tr`.
        """
        has_won, attempts = await WordleGameView(
            self,
            lang=lang,
            length=length,
            max_attempts=max_attempts,
        ).start(ctx)
        data = await self.config.member(ctx.author).all()
        data["games"] += 1
        if has_won:
            data["wins"] += 1
            data["guess_distribution"][len(attempts) - 1] += 1
        await self.config.member(ctx.author).set(data)

    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    @commands.command()
    async def wordlestats(
        self,
        ctx: commands.Context,
        *,
        member: discord.Member = commands.Author,
    ) -> None:
        """Show the stats for the Wordle game."""
        data = await self.config.member(member).all()
        embed = discord.Embed(
            title=_("Wordle Game Stats"),
            description=_(
                ">>> **Games played**: {games}\n**Wins**: {wins}\n**Win rate:** {win_rate:.2%}",
            ).format(
                games=data["games"],
                wins=data["wins"],
                win_rate=data["wins"] / data["games"] if data["games"] else 0,
            ),
            color=await ctx.embed_color(),
            timestamp=ctx.message.created_at,
        )
        embed.set_author(
            name=member.display_name,
            icon_url=member.display_avatar,
        )
        embed.set_thumbnail(url=member.display_avatar)
        if data["games"]:
            embed.add_field(
                name=_("Guess distribution:"),
                value="\n".join(
                    [
                        _("- **{count}** guess{es} with {i} attempts").format(
                            count=count,
                            i=i,
                            es="es" if count > 1 else "",
                        )
                        for i, count in enumerate(data["guess_distribution"], start=1)
                        if count > 0
                    ],
                ),
            )
        embed.set_footer(
            text=ctx.guild.name,
            icon_url=ctx.guild.icon,
        )
        await ctx.send(embed=embed)
