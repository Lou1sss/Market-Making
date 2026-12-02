"""Built-in estimation questions. Add your own here.

Each question gets three hints, revealed one per phase after a blind first phase (so 4 phases).
Hints are deliberately varied: a floor on its own, a ceiling on its own, a related fact you can
reason from, a point on a timeline, a comparison with something of the same kind. Taken together
they narrow the range step by step without handing over the answer early.

Every hint carries the numeric range it implies, (lo, hi) with None for an open side, in the same
unit as the answer. Bots use these ranges to update their beliefs; players only see the text.
Answers of a million or more are asked in thousands or millions, so a price is a few digits.
"""

# (category, question, answer, unit, [(hint text, lo, hi) x 3], note shown at settlement)
_BANK = [
    # ---- math / probability ----
    ("Math", "How many different 5-card hands can be dealt from a 52-card deck?", 2598.96, "thousand hands", [
        ("More than a million hands.", 1000, None),
        ("Fewer than the number of people living in Chicago (about 2.7 million).", None, 2700),
        ("A royal flush is 4 of these hands and comes up roughly once in every 500,000 to 750,000 deals.", 2000, 3000),
    ], "C(52,5) = 2,598,960 hands"),
    ("Math", "How many distinct arrangements are there of the letters in MISSISSIPPI?", 34650, "arrangements", [
        ("Fewer than a million.", None, 1e6),
        ("More than 25,000.", 25000, None),
        ("Swapping the two P's never changes the word, so the answer is even, and it is below 45,000.", None, 45000),
    ], "11! / (4!·4!·2!)"),
    ("Math", "In a group of 23 people, what is the chance that at least two share a birthday? (365 days, uniform)", 50.7, "%", [
        ("With 10 people the chance is about 12%.", 12, None),
        ("With 40 people it is about 89%.", None, 89),
        ("With 20 people it is about 41%; with 30 people about 71%.", 41, 71),
    ], "≈ 50.73%"),
    ("Math", "How many rolls of a fair die does it take, on average, to see all six faces?", 14.7, "rolls", [
        ("For a coin (two faces) the average is 3 tosses.", 6, 60),
        ("Once you have five faces, waiting for the sixth alone takes 6 rolls on average.", 9, None),
        ("More than 12 rolls, fewer than 20.", 12, 20),
    ], "6 × (1 + 1/2 + … + 1/6) = 14.7"),
    ("Math", "How many digits does 2^100 have?", 31, "digits", [
        ("More than 20 digits.", 20, None),
        ("Fewer than 50 digits.", None, 50),
        ("2^10 = 1,024: a little over a thousand.", 28, 35),
    ], "100 × log10(2) ≈ 30.1"),
    ("Math", "How many trailing zeros does 100! have?", 24, "zeros", [
        ("Every trailing zero needs a factor of 10, that is one 2 and one 5.", None, None),
        ("Fewer than 30.", None, 30),
        ("More than 100 ÷ 5 = 20.", 20, None),
    ], "⌊100/5⌋ + ⌊100/25⌋"),
    ("Math", "How many prime numbers are there below 1000?", 168, "primes", [
        ("There are 25 primes below 100.", 60, 250),
        ("Fewer than 200.", None, 200),
        ("More than one in seven of the numbers (about 143).", 143, None),
    ], ""),
    ("Math", "How many squares of all sizes are there on an 8×8 chessboard?", 204, "squares", [
        ("64 of them are 1×1.", 64, None),
        ("There are 49 squares of size 2×2.", 113, None),
        ("Fewer than 240.", None, 240),
    ], "1² + 2² + … + 8²"),
    ("Math", "How many seconds are there in a 365-day year?", 31.536, "million seconds", [
        ("More than 10 million.", 10, None),
        ("Fewer than 50 million.", None, 50),
        ("An hour has 3,600 seconds.", 25, 40),
    ], "365 × 86,400 = 31,536,000 seconds"),
    ("Math", "How many digits do you write when writing out every number from 1 to 1000?", 2893, "digits", [
        ("1 to 9 take 9 digits; 10 to 99 take 180.", 189, None),
        ("Fewer than 4,000.", None, 4000),
        ("More than 2,500.", 2500, None),
    ], "9 + 180 + 2700 + 4"),
    # ---- science ----
    ("Science", "What is the speed of light in a vacuum, in km/s?", 299792, "km/s", [
        ("Sunlight takes about 8 minutes to reach Earth.", 1e5, 1e6),
        ("More than 200,000 km/s.", 2e5, None),
        ("In one second, light could go around the equator (40,075 km) about seven times.", 2.6e5, 3.4e5),
    ], "299,792.458 km/s"),
    ("Science", "How many bones are in the adult human body?", 206, "bones", [
        ("A newborn has around 270 to 300; many fuse as we grow.", None, 300),
        ("Each hand has 27 bones.", 100, None),
        ("More than 200.", 200, None),
    ], ""),
    ("Science", "How many named elements are in the periodic table?", 118, "elements", [
        ("Uranium, the heaviest element common in nature, is number 92.", 92, None),
        ("The newest names were added in 2016, completing the seventh row.", 92, 200),
        ("Fewer than 130.", None, 130),
    ], ""),
    ("Science", "What is the melting point of pure iron, in °C?", 1538, "°C", [
        ("Higher than aluminium's (660 °C).", 660, None),
        ("Lower than tungsten's (3,422 °C).", None, 3422),
        ("Higher than copper's (1,085 °C) and lower than platinum's (1,768 °C).", 1085, 1768),
    ], ""),
    ("Science", "What is the speed of sound in air at 20°C, in m/s?", 343, "m/s", [
        ("A jet airliner cruises at about 250 m/s, below the speed of sound.", 250, None),
        ("Slower than 500 m/s.", None, 500),
        ("Count about 3 seconds per kilometre between a lightning flash and its thunder.", 300, 380),
    ], ""),
    ("Science", "What is the atomic number of gold (Au)?", 79, "", [
        ("Gold is heavier than iron (26) and silver (47).", 47, None),
        ("Lead is 82, and gold is a little lighter than lead.", None, 82),
        ("More than 70.", 70, None),
    ], ""),
    ("Science", "What is the average distance from Earth to the Sun (1 AU), in millions of km?", 149.6, "million km", [
        ("More than 100 million km.", 100, None),
        ("Sunlight takes about 8 minutes to get here.", 100, 200),
        ("The Sun is roughly 300 to 500 times further away than the Moon (384,000 km).", 115, 192),
    ], ""),
    ("Science", "What is the average distance from Earth to the Moon, in km?", 384400, "km", [
        ("More than 100,000 km.", 1e5, None),
        ("Light gets there in between one and two seconds.", 3e5, 6e5),
        ("Between 25 and 35 Earths (12,700 km across) would fit in the gap.", 3.18e5, 4.45e5),
    ], ""),
    ("Science", "What is Earth's equatorial diameter, in km?", 12756, "km", [
        ("Bigger than the Moon (3,474 km across).", 3474, None),
        ("Smaller than 20,000 km.", None, 2e4),
        ("The circumference is between 35,000 and 45,000 km.", 11100, 14300),
    ], ""),
    ("Science", "How many chromosomes are in a human body cell?", 46, "chromosomes", [
        ("Chimpanzees have 48.", 30, 70),
        ("They come in pairs, so the number is even.", None, None),
        ("Between 40 and 50.", 40, 50),
    ], ""),
    # ---- general knowledge ----
    ("General", "How tall is Mount Everest, in metres? (2020 survey)", 8848.86, "m", [
        ("Higher than Mont Blanc (4,806 m) and Kilimanjaro (5,895 m).", 5895, None),
        ("Airliners cruise at about 10,000 to 12,000 m, comfortably above it.", None, 10000),
        ("K2, the second-highest mountain, is 8,611 m.", 8611, None),
    ], ""),
    ("General", "How tall is the Burj Khalifa in Dubai, in metres?", 828, "m", [
        ("Taller than the Eiffel Tower (330 m).", 330, None),
        ("Not quite a kilometre.", None, 1000),
        ("More than twice the roof height of the Empire State Building (381 m).", 762, None),
    ], ""),
    ("General", "How many member states does the United Nations have?", 193, "members", [
        ("It was founded in 1945 with 51 members.", 51, None),
        ("FIFA has 211 member associations, more than the UN has members.", None, 211),
        ("More than 180.", 180, None),
    ], ""),
    ("General", "In what year was the Eiffel Tower completed?", 1889, "", [
        ("Before the First World War (1914).", None, 1914),
        ("After Gustave Eiffel built the iron frame inside the Statue of Liberty (dedicated 1886).", 1886, None),
        ("It was the entrance arch of a World's Fair that marked a famous centenary.", 1880, 1900),
    ], ""),
    ("General", "How many keys does a standard piano have?", 88, "keys", [
        ("Each octave has 7 white keys and 5 black ones.", 60, 120),
        ("More than 80.", 80, None),
        ("The keyboard spans a little over 7 octaves.", 84, 96),
    ], ""),
    ("General", "In what year was the first iPhone released?", 2007, "", [
        ("After the first iPod (2001).", 2001, None),
        ("Before the first iPad (2010).", None, 2010),
        ("The same year Amazon released its first Kindle.", 2005, 2009),
    ], ""),
    ("General", "How long is the Great Wall of China including all its branches, in km? (2012 official survey)", 21196, "km", [
        ("Longer than the flight from Beijing to London (about 8,100 km).", 8100, None),
        ("Shorter than Earth's circumference (40,075 km).", None, 40075),
        ("Roughly half the length of the equator.", 15000, 25000),
    ], ""),
    ("General", "How many men's FIFA World Cups were held up to and including 2022?", 22, "tournaments", [
        ("The first was held in 1930.", 10, 24),
        ("It is held every four years.", 15, 24),
        ("Two tournaments were cancelled because of the Second World War.", 20, 24),
    ], ""),
]

HINTS_PER_QUESTION = 3


def implied_range(bounds) -> tuple[float | None, float | None]:
    """The interval left once every hint so far is taken into account."""
    lo = max((b[0] for b in bounds if b[0] is not None), default=None)
    hi = min((b[1] for b in bounds if b[1] is not None), default=None)
    return lo, hi


QUESTIONS: list[dict] = []
for _cat, _q, _a, _u, _hints, _note in _BANK:
    assert _a < 1e6, (_q, "ask it in thousands / millions")
    assert len(_hints) == HINTS_PER_QUESTION, _q
    for _text, _lo, _hi in _hints:
        assert (_lo is None or _lo < _a) and (_hi is None or _a < _hi), (_q, _text)
    QUESTIONS.append({"category": _cat, "q": _q, "answer": _a, "unit": _u, "note": _note,
                      "hints": [h[0] for h in _hints], "bounds": [(h[1], h[2]) for h in _hints]})

CATEGORIES = sorted({q["category"] for q in QUESTIONS})
