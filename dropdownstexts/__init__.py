import importlib
import sys

from redbot.core import errors

try:
    import AAA3A_utils
except ModuleNotFoundError:
    raise errors.CogLoadError(
        "The needed utils to run the cog were not found. Please execute the command `[p]pipinstall git+https://github.com/AAA3A-AAA3A/AAA3A_utils.git`. A restart of the bot isn't necessary.",
    )
modules = sorted(
    [module for module in sys.modules if module.split(".")[0] == "AAA3A_utils"],
    reverse=True,
)
for module in modules:
    try:
        importlib.reload(sys.modules[module])
    except ModuleNotFoundError:
        pass
del AAA3A_utils

import json
from pathlib import Path

from redbot.core.bot import Red

from .dropdownstexts import DropdownsTexts

with open(Path(__file__).parent / "info.json") as fp:
    __red_end_user_data_statement__ = json.load(fp)["end_user_data_statement"]


async def setup(bot: Red) -> None:
    cog = DropdownsTexts(bot)
    await bot.add_cog(cog)
