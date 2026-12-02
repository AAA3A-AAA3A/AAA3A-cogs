"""The form helper the Dashboard cog gives to third-party cogs, against the installed WTForms.

`dashboard/rpc/form.py` patches `Field.__init__` so every select field also selects its default
value. That patch used to wrap a private WTForms method which WTForms 3.3 removed, so building any
form with a select field raised `AttributeError` for every third-party cog page.

Run with: python -m unittest discover -s tests -v
"""

import asyncio
import importlib.util
import unittest
import warnings
from pathlib import Path
from types import SimpleNamespace

from wtforms import Field, SelectField, SelectMultipleField, StringField
from wtforms.fields import choices as wtforms_choices

FORM_PATH = Path(__file__).resolve().parents[1] / "dashboard" / "rpc" / "form.py"
SELECT_CHOICE = getattr(wtforms_choices, "SelectChoice", None)  # WTForms >= 3.3

spec = importlib.util.spec_from_file_location("dashboard_rpc_form", FORM_PATH)
form_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(form_module)


def choices(*pairs):
    """Declare `(value, label)` choices the way the installed WTForms wants them."""
    if SELECT_CHOICE is None:
        return [tuple(pair) for pair in pairs]
    return [SELECT_CHOICE(value, label) for value, label in pairs]


def grouped(**groups):
    """Declare grouped choices: `optgroup` on WTForms >= 3.3, where dict `choices` are deprecated."""
    if SELECT_CHOICE is None:
        return {name: choices(*pairs) for name, pairs in groups.items()}
    return [
        SELECT_CHOICE(value, label, optgroup=name)
        for name, pairs in groups.items()
        for value, label in pairs
    ]


def build_form_class(method="GET", form_data=None):
    """Call `get_form_class` like the RPC layer does and return the `Form` base it provides."""
    bot = SimpleNamespace(owner_ids=set())
    third_party_cog = SimpleNamespace(qualified_name="ThirdParty")
    result = asyncio.run(
        form_module.get_form_class(
            SimpleNamespace(bot=bot),
            third_party_cog=third_party_cog,
            method=method,
            csrf_token=("raw-token", "signed-token"),
            wtf_csrf_secret_key=b"k" * 32,
            data={"form": form_data or {}, "json": {}},
            user=SimpleNamespace(id=1),
        ),
    )
    return result[0]


def options(html):
    """`(value, selected)` for each `<option>` in the rendered field."""
    import re

    found = []
    for attrs in re.findall(r"<option\b([^>]*)>", str(html)):
        value = re.search(r'value="([^"]*)"', attrs)
        found.append((value.group(1) if value else "", "selected" in attrs))
    return found


class DashboardFormTests(unittest.TestCase):
    def tearDown(self):
        # `get_form_class` patches `Field.__init__`; the cog restores it after every request.
        Field.__init__ = form_module.INITIAL_INIT_FIELD

    def test_a_select_field_renders_its_choices(self):
        base = build_form_class()

        class Settings(base):
            colour = SelectField(choices=choices(("red", "Red"), ("blue", "Blue")))

        html = Settings().colour()
        self.assertEqual([value for value, _ in options(html)], ["red", "blue"])

    def test_the_default_is_selected(self):
        base = build_form_class()

        class Settings(base):
            colour = SelectField(
                choices=choices(("red", "Red"), ("blue", "Blue")),
                default="blue",
            )

        self.assertEqual(options(Settings().colour()), [("red", False), ("blue", True)])

    def test_a_default_assigned_after_construction_is_selected(self):
        base = build_form_class()

        class Settings(base):
            colour = SelectField(choices=choices(("red", "Red"), ("blue", "Blue")))

        form = Settings()
        form.colour.default = "blue"
        self.assertEqual(options(form.colour()), [("red", False), ("blue", True)])

    def test_a_multiple_select_selects_every_default(self):
        base = build_form_class()

        class Settings(base):
            roles = SelectMultipleField(
                choices=choices(("a", "A"), ("b", "B"), ("c", "C")),
                default=["a", "c"],
            )

        self.assertEqual(
            options(Settings().roles()),
            [("a", True), ("b", False), ("c", True)],
        )

    def test_grouped_choices_keep_their_groups_and_defaults(self):
        base = build_form_class()

        class Settings(base):
            channel = SelectField(
                choices=grouped(
                    Text=(("t1", "general"), ("t2", "chat")),
                    Voice=(("v1", "lounge"),),
                ),
                default="v1",
            )

        html = str(Settings().channel())
        self.assertIn('<optgroup label="Text">', html)
        self.assertIn('<optgroup label="Voice">', html)
        self.assertEqual(
            options(html),
            [("t1", False), ("t2", False), ("v1", True)],
        )

    def test_a_submitted_form_reads_the_chosen_value(self):
        base = build_form_class(
            method="POST",
            form_data={"colour": "blue", "csrf_token": "signed-token"},
        )

        class Settings(base):
            colour = SelectField(choices=choices(("red", "Red"), ("blue", "Blue")))

        form = Settings()
        self.assertEqual(form.colour.data, "blue")

    def test_other_fields_are_not_affected(self):
        base = build_form_class()

        class Settings(base):
            name = StringField(default="Alice")

        self.assertIn('value="Alice"', str(Settings().name()))

    def test_no_deprecation_warnings_with_select_choices(self):
        if SELECT_CHOICE is None:
            self.skipTest("WTForms < 3.3 does not warn.")
        base = build_form_class()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            class Settings(base):
                colour = SelectField(choices=choices(("red", "Red")), default="red")
                roles = SelectMultipleField(choices=choices(("a", "A")), default=["a"])

            form = Settings()
            form.colour()
            form.roles()
        self.assertEqual([str(w.message) for w in caught], [])

    def test_the_warning_check_can_fail(self):
        """Control for the test above: tuple choices do warn, so silence there means something."""
        if SELECT_CHOICE is None:
            self.skipTest("WTForms < 3.3 does not warn.")
        base = build_form_class()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")

            class Settings(base):
                colour = SelectField(choices=[("red", "Red")])

            Settings().colour()
        self.assertTrue(any("SelectChoice" in str(w.message) for w in caught))


if __name__ == "__main__":
    unittest.main()
