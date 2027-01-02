"""Boot animation: a compass rose turns behind the Quartermaster spyglass.

Only the rose moves. The frame, the plaque, the spyglass and the name are drawn once for each screen size. Every frame
then draws the rose over an enlarged copy of the frame and shrinks it, which keeps its thin edges sharp at any angle."""

from functools import lru_cache
import math

from PIL import Image, ImageDraw

from quartermaster.ui.gfx import H, W, font, image

GOLD = (245, 179, 1)
WHITE = (255, 255, 255)
GRAY = (118, 118, 118)
BLACK = (0, 0, 0)
PLAQUE = (17, 17, 17)
NIGHT = (6, 6, 8)
NAME = "QUARTERMASTER"
SPYGLASS = "boot-spyglass.png"
DEGREES_PER_SECOND = 15.0
ENLARGED = 3
# On a screen 170 pixels high: the radius of the compass, and the width of the spyglass in front of it.
RADIUS, CENTER, SPYGLASS_WIDTH, NAME_TOP = 74, 75, 108, 149
# The compass is measured in units of 1/590 of its radius. Each octagon is filled over the one before it.
UNITS = 590
FRAME = ((447, WHITE), (436, BLACK), (413, GOLD), (402, BLACK), (367, WHITE), (356, NIGHT))
PLAQUES = ((247, WHITE), (235, BLACK), (227, GOLD), (219, PLAQUE))
# (eighths of a turn from north, tip, where the point leaves the star, half its width there, half its gold tip)
SHORT, LONG, NORTH = (385, 190, 72), (520, 165, 96), (545, 165, 96)
POINTS = [(eighth,) + SHORT for eighth in (1, 3, 5, 7)] + [(0,) + NORTH] + [(eighth,) + LONG for eighth in (2, 4, 6)]
EDGE, TIP_EDGE, GOLD_TIP = 9, 36, 0.22


def _octagon(draw, center, radius, color):
    a = radius * math.tan(math.pi / 8)
    draw.polygon([(center + x, center + y) for x, y in ((-a, -radius), (a, -radius), (radius, -a), (radius, a),
                                                        (a, radius), (-a, radius), (-radius, a), (-radius, -a))],
                 fill=color)


class _Scene:
    """Everything that stands still, for one screen size."""

    def __init__(self, width, height):
        scale = height / H
        self.half = math.ceil(RADIUS * scale)
        self.left, self.top = width // 2 - self.half, max(0, round(CENTER * scale) - self.half)
        self.unit = RADIUS * scale * ENLARGED / UNITS
        side = 2 * self.half * ENLARGED
        self.middle = side / 2
        self.ground = Image.new("RGB", (side, side), NIGHT)
        draw = ImageDraw.Draw(self.ground)
        for radius, color in FRAME:
            _octagon(draw, self.middle, radius * self.unit, color)
        self.front = self._front(round(SPYGLASS_WIDTH * scale))
        self.page = self._page(width, height, scale)

    def _front(self, width):
        side = self.ground.width
        front = Image.new("RGBA", (side, side), (0, 0, 0, 0))
        draw = ImageDraw.Draw(front)
        for radius, color in PLAQUES:
            _octagon(draw, self.middle, radius * self.unit, color)
        front = front.resize((2 * self.half, 2 * self.half), Image.Resampling.LANCZOS)
        try:
            art = image(SPYGLASS)
        except Exception:
            return front
        art = art.crop(art.getbbox())
        art = art.resize((width, round(art.height * width / art.width)), Image.Resampling.LANCZOS)
        front.alpha_composite(art, (self.half - art.width // 2, self.half - art.height // 2))
        return front

    @staticmethod
    def _page(width, height, scale):
        """The ground with the name, which is drawn enlarged too: small letters would stand unevenly apart."""
        k = 4
        page = Image.new("RGB", (width, height), NIGHT)
        top = round(NAME_TOP * scale)
        strip = Image.new("L", (width * k, (height - top) * k))
        draw = ImageDraw.Draw(strip)
        def spaced(size):
            f, gap = font("display", int(size)), int(size) / 8
            return f, gap, sum(f.getlength(letter) for letter in NAME) + gap * (len(NAME) - 1)
        size = 16 * scale * k
        f, gap, wide = spaced(size)
        if wide > strip.width * 0.92:
            f, gap, wide = spaced(size * strip.width * 0.92 / wide)
        x = (strip.width - wide) / 2
        for letter in NAME:
            draw.text((x, 0), letter, font=f, fill=255)
            x += f.getlength(letter) + gap
        page.paste(GOLD, (0, top), strip.resize((width, height - top), Image.Resampling.LANCZOS))
        return page

    def draw(self, angle):
        picture = self.ground.copy()
        self._rose(ImageDraw.Draw(picture), angle)
        picture = picture.reduce(ENLARGED)
        picture.paste(self.front, (0, 0), self.front)
        page = self.page.copy()
        page.paste(picture, (self.left, self.top))
        return page

    def _rose(self, draw, angle):
        for eighth, tip, base, half in POINTS:
            turn = math.radians(angle + eighth * 45)
            out_x, out_y = math.sin(turn) * self.unit, -math.cos(turn) * self.unit
            side_x, side_y = math.cos(turn) * self.unit, math.sin(turn) * self.unit

            def at(out, side):
                return (self.middle + out * out_x + side * side_x, self.middle + out * out_y + side * side_y)
            middle = at(0, 0)
            draw.polygon([at(tip + TIP_EDGE, 0), at(base - EDGE, half + EDGE), middle, at(base - EDGE, -half - EDGE)],
                         fill=WHITE)
            draw.polygon([at(tip, 0), at(base, -half), middle], fill=BLACK)
            draw.polygon([at(tip, 0), at(base, half), middle], fill=GRAY)
            if eighth == 0:
                down = tip - (tip - base) * GOLD_TIP
                draw.polygon([at(tip, 0), at(down, half * GOLD_TIP), at(down, -half * GOLD_TIP)], fill=GOLD)


@lru_cache(maxsize=2)
def _scene(width, height):
    return _Scene(width, height)


def frame(seconds, size=None):
    """The compass this long after it set off. It never stops turning. `size` is the side of a square screen."""
    return _scene(size or W, size or H).draw(seconds * DEGREES_PER_SECOND % 360)
