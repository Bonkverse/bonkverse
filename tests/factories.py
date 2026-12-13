"""factory_boy factories for Bonkverse models.

One factory per model that tests need; add new ones here rather than
building model instances by hand inside tests.
"""

import factory

from accounts.models import BonkUser
from skins.models import CategoryCover, Skin, SkinReport
from players.models import BonkPlayer


# A real one-layer skin code (shape 13, light gray on a black base). Codes are
# checked (core.bonk.SkinCode.parse) wherever a client supplies one.
SKIN_CODE = "CgcDYQACCQMBCgcFYWwAAQANPhmZmgAAAAAAAAAAAAAAAAAAAPr6+gAAAAA="
# The same code URL-encoded twice, as some BonkLeagues/BonxBot codes arrive.
SKIN_CODE_DOUBLE_ENCODED = SKIN_CODE.replace("+", "%252B").replace("=", "%253D")


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = BonkUser
        django_get_or_create = ("username",)

    username = factory.Sequence(lambda n: f"tester{n}")
    is_staff = False


class BonkPlayerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = BonkPlayer

    bonk_id = factory.Sequence(lambda n: 100_000 + n)
    username = factory.Sequence(lambda n: f"player{n}")


class SkinFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Skin

    name = factory.Sequence(lambda n: f"Test Skin {n}")
    creator = "tester0"
    skin_code = SKIN_CODE
    labels = {"style": "Minimalist", "themes": [], "objects": [], "colors": ["red"]}


class SkinReportFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = SkinReport

    skin = factory.SubFactory(SkinFactory)
    reason = "inappropriate"


class CategoryCoverFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = CategoryCover

    category = "animals"
    skin = factory.SubFactory(SkinFactory)


def wear_code(*, layers=1, scale=1.0, angle=0.0, x=0.0, y=0.0) -> str:
    """A skin code with `layers` circles, written as bonk.io writes them; the
    first circle gets the given scale, angle and position (for Wear's checks)."""
    import base64
    import struct

    out = bytearray([0x0A, 0x07, 0x03, 0x61, 0x00, 0x02, 0x09])
    count = 2 * layers + 1
    out += bytes([count]) if count < 0x80 else bytes([0x80 | count >> 7, count & 0x7F])
    out.append(0x01)
    for n in range(layers):
        out += bytes([0x0A, 0x07, 0x05, 0x61, 0x6C]) if n == 0 else bytes([0x0A, 0x05])
        values = (scale, angle, x, y) if n == 0 else (1.0, 0.0, 0.0, 0.0)
        out += struct.pack(">HHffffBBI", 1, 13, *values, 0, 0, 0x112233)
    out += (0x112233).to_bytes(4, "big")
    return base64.b64encode(bytes(out)).decode()
