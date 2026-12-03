import pytest

from nex.commands import parse

CASES = {
    # next
    "Next.": ("next", None), "lanjut": ("next", None), "Oke, lanjut!": ("next", None),
    "next slide": ("next", None), "slide berikutnya": ("next", None), "slide selanjutnya": ("next", None),
    "lanjut ke slide berikutnya": ("next", None), "kita lanjut": ("next", None), "Next, next.": ("next", None),
    # previous
    "Back": ("prev", None), "balik": ("prev", None), "previous slide": ("prev", None),
    "slide sebelumnya": ("prev", None), "kembali ke slide sebelumnya": ("prev", None),
    # go to slide
    "Slide 2.": ("goto", 2), "slide dua": ("goto", 2), "slide ke-5": ("goto", 5),
    "go to slide twelve": ("goto", 12), "Slide 10": ("goto", 10), "slide dua belas": ("goto", 12),
    "back to slide 3": ("goto", 3), "balik ke slide dua": ("goto", 2), "slide 15": ("goto", 15),
    "kembali ke slide 3": ("goto", 3),
    # first / last slide (from the progress deck)
    "slide pertama": ("goto", 1), "first slide": ("goto", 1), "kembali ke slide pertama": ("goto", 1),
    "slide terakhir": ("last", None), "last slide": ("last", None), "the last slide": ("last", None),
    "ke slide terakhir": ("last", None),
    # stop / resume listening (from the progress deck)
    "stop": ("pause", None), "Stop.": ("pause", None), "berhenti": ("pause", None), "oke berhenti": ("pause", None),
    "mulai": ("resume", None), "Mulai!": ("resume", None),
    "kita mulai": ("resume", None),  # harmless: "mulai" only does something while paused
    # small ASR slips (fuzzy match)
    "lanjud": ("next", None), "bali": ("prev", None), "slaid tiga": ("goto", 3),
    # silence / non-commands
    "slide": None, "": None, "selamat pagi": None, "terima kasih": None, "slide nol": None, "oke": None,
    "dua": None, "lanjut dua": None, "next back": None,
}

# Phrases presenters say mid-explanation and then pause after. Every one of these used to change
# the slide; in a real talk none of them may.
IN_TALK = [
    "dan selanjutnya", "yang berikutnya", "langkah berikutnya", "selanjutnya", "berikutnya",
    "kita kembali", "kembali ke topik", "kembali", "sebelumnya", "balik lagi", "next step", "next time",
    "maju ke depan", "mundur sedikit", "di slide dua tadi", "slide tiga tadi", "tadi di slide 5 kita lihat",
    "the next topic is speech recognition", "kita kembali ke pembahasan awal tadi",
    "pertama kedua dan selanjutnya kita bahas fitur",
    "pertama", "yang terakhir", "terakhir", "mulai dari awal", "berhenti sebentar",
    "stop motion", "berhenti di slide 3", "last time", "first step",
]


@pytest.mark.parametrize("text,want", CASES.items())
def test_parse(text, want):
    assert parse(text) == want


@pytest.mark.parametrize("text", IN_TALK)
def test_explanation_phrases_never_move_the_slide(text):
    assert parse(text) is None


# --- Shortcut tests --------------------------------------------------------

SHORTCUT_CASES_PPT = {
    "layar hitam": ("shortcut", "blackout"),
    "black screen": ("shortcut", "blackout"),
    "blackout": ("shortcut", "blackout"),
    "layar putih": ("shortcut", "whiteout"),
    "white screen": ("shortcut", "whiteout"),
    "whiteout": ("shortcut", "whiteout"),
    "laser": ("shortcut", "laser"),
    "laser pointer": ("shortcut", "laser"),
    "pena": ("shortcut", "pen"),
    "pen": ("shortcut", "pen"),
    "ink": ("shortcut", "pen"),
    "keluar presentasi": ("shortcut", "exit"),
    "exit slideshow": ("shortcut", "exit"),
    "keluar": ("shortcut", "exit"),
}


@pytest.mark.parametrize("text,want", SHORTCUT_CASES_PPT.items())
def test_shortcut_parse_powerpoint(text, want):
    assert parse(text, profile="powerpoint") == want


def test_shortcut_disabled():
    assert parse("laser", profile="powerpoint", disabled_shortcuts=("laser",)) is None


def test_shortcut_disabled_blackout():
    assert parse("layar hitam", profile="powerpoint", disabled_shortcuts=("blackout",)) is None


def test_canva_has_no_whiteout():
    assert parse("layar putih", profile="canva") is None


def test_canva_has_no_laser():
    assert parse("laser", profile="canva") is None


def test_canva_has_blackout():
    assert parse("layar hitam", profile="canva") == ("shortcut", "blackout")


def test_canva_has_exit():
    assert parse("keluar", profile="canva") == ("shortcut", "exit")
    assert parse("exit present", profile="canva") == ("shortcut", "exit")


def test_google_slides_has_whiteout():
    assert parse("layar putih", profile="google_slides") == ("shortcut", "whiteout")
    assert parse("white screen", profile="google_slides") == ("shortcut", "whiteout")


def test_google_slides_has_blackout():
    assert parse("layar hitam", profile="google_slides") == ("shortcut", "blackout")
    assert parse("blackout", profile="google_slides") == ("shortcut", "blackout")


def test_google_slides_has_exit():
    assert parse("keluar presentasi", profile="google_slides") == ("shortcut", "exit")
    assert parse("exit presentation", profile="google_slides") == ("shortcut", "exit")


def test_google_slides_has_no_laser():
    assert parse("laser", profile="google_slides") is None
    assert parse("pena", profile="google_slides") is None


def test_nav_commands_take_priority_over_shortcuts():
    """Navigation words like 'next', 'back' must still be navigation, not shortcuts."""
    assert parse("lanjut", profile="powerpoint") == ("next", None)
    assert parse("balik", profile="powerpoint") == ("prev", None)
    assert parse("slide 3", profile="powerpoint") == ("goto", 3)


SHORTCUT_IN_TALK = [
    "kita lihat layar hitam di sebelah kiri",
    "warna putih dan hitam",
    "exit the building",
    "tolong ambil pena dari meja",
    "laser bisa digunakan untuk presentasi",
]


@pytest.mark.parametrize("text", SHORTCUT_IN_TALK)
def test_shortcut_phrases_in_speech_do_not_trigger(text):
    assert parse(text, profile="powerpoint") is None


# --- Undo ("batal") ----------------------------------------------------------

UNDO_CASES = [
    "batal", "Batal!", "batalkan", "Batalkan.", "undo", "Undo.", "oke batal", "ya batalkan", "tolong undo",
    "salah slide", "slide salah", "Salah slide!", "oke salah slide",
    # small ASR slips (fuzzy match)
    "batall", "batalin", "batalkn",
]

# "salah" is everyday speech ("salah satu", quiz answers), and "batal" inside a sentence is speech too
UNDO_IN_TALK = [
    "salah", "salah satu", "salah satu contohnya", "jawabannya salah", "itu salah", "salah dua",
    "acaranya batal karena hujan", "rapatnya batal", "jangan batal", "batal lanjut", "batal ke slide 3",
    "undo the change", "slide salah satu", "salah lanjut",
    # real words close to "batal" that must not be fuzzy-matched into it
    "fatal", "natal", "batas", "bantal",
]


@pytest.mark.parametrize("text", UNDO_CASES)
def test_undo_parse(text):
    assert parse(text) == ("undo", None)


@pytest.mark.parametrize("text", UNDO_IN_TALK)
def test_undo_words_in_speech_do_nothing(text):
    assert parse(text) is None


def test_undo_does_not_steal_nearby_commands():
    """Fuzzy matching must keep balik/lanjut(kan) apart from batal/batalkan."""
    for text, want in {"balik": ("prev", None), "bali": ("prev", None), "lanjut": ("next", None),
                       "lanjutkan": ("next", None), "lanjud": ("next", None), "mundur": None}.items():
        assert parse(text) == want


# --- Wake word ("NEX ...") ---------------------------------------------------
# With the wake word on, only utterances that start with NEX are commands.

WAKE_CASES = {
    "nex lanjut": ("next", None), "NEX, lanjut!": ("next", None), "Nex next.": ("next", None),
    "nex balik": ("prev", None), "nex slide empat": ("goto", 4), "nex slide 4": ("goto", 4),
    "nex slide terakhir": ("last", None), "nex kembali ke slide pertama": ("goto", 1),
    "nex next slide": ("next", None), "nex lanjud": ("next", None),  # fuzzy still works after NEX
    # how Whisper spells NEX
    "neks lanjut": ("next", None), "necks, lanjut": ("next", None), "nexs slide dua": ("goto", 2),
    # "next" is both a spelling of NEX and a NEXT command word: the first one is the wake word
    "next lanjut": ("next", None), "Next, next.": ("next", None), "next slide 4": ("goto", 4),
    "next balik": ("prev", None), "next next slide": ("next", None),
    # fillers before the wake word
    "oke nex lanjut": ("next", None), "Ya, NEX, slide dua.": ("goto", 2), "hei nex balik": ("prev", None),
    "oke, nex, oke lanjut": ("next", None),
}

WAKE_NONE = [
    # no wake word
    "lanjut", "balik", "slide 4", "slide terakhir", "Oke, lanjut!",
    # bare "next" is only the wake word, nothing is left to do
    "next", "Next.", "next slide", "oke next",
    # wake word alone, or followed by speech
    "nex", "NEX.", "oke nex", "nex selamat pagi", "nex kembali ke topik", "nex next step",
    "nex lanjut dua", "next time", "next step",
    # NEX / next in the middle or at the end of a sentence
    "lanjut nex", "kita lihat nex lanjut", "the next topic is speech recognition", "the next slide",
    "di slide dua tadi nex", "kita lanjut next",
    # sounds-alike words that are not accepted as NEX
    "nexus lanjut", "nek lanjut", "neck lanjut",
]


@pytest.mark.parametrize("text,want", WAKE_CASES.items())
def test_wake_word_commands(text, want):
    assert parse(text, wake_word=True) == want


@pytest.mark.parametrize("text", WAKE_NONE)
def test_wake_word_required(text):
    assert parse(text, wake_word=True) is None


@pytest.mark.parametrize("text,want", CASES.items())
def test_wake_word_prefix_keeps_every_command(text, want):
    assert parse("nex " + text, wake_word=True) == want


@pytest.mark.parametrize("text", [t for t in CASES if not t.lower().startswith("next")])
def test_wake_word_on_ignores_commands_without_nex(text):
    assert parse(text, wake_word=True) is None


@pytest.mark.parametrize("text", IN_TALK + SHORTCUT_IN_TALK)
def test_wake_word_explanation_phrases_stay_speech(text):
    assert parse(text, wake_word=True) is None
    assert parse("nex " + text, wake_word=True) is None


def test_wake_word_off_is_unchanged():
    assert parse("lanjut", wake_word=False) == ("next", None)
    assert parse("next", wake_word=False) == ("next", None)
    assert parse("slide 4", wake_word=False) == ("goto", 4)


def test_wake_word_shortcuts():
    assert parse("nex layar hitam", wake_word=True) == ("shortcut", "blackout")
    assert parse("oke nex keluar presentasi", wake_word=True) == ("shortcut", "exit")
    assert parse("next laser", wake_word=True) == ("shortcut", "laser")
    assert parse("layar hitam", wake_word=True) is None
    assert parse("laser", wake_word=True) is None
    assert parse("nex laser", disabled_shortcuts=("laser",), wake_word=True) is None
    assert parse("nex layar putih", profile="canva", wake_word=True) is None
    assert parse("nex layar putih", profile="google_slides", wake_word=True) == ("shortcut", "whiteout")


def test_wake_word_pause_and_resume():
    assert parse("nex berhenti", wake_word=True) == ("pause", None)
    assert parse("NEX, stop.", wake_word=True) == ("pause", None)
    assert parse("nex mulai", wake_word=True) == ("resume", None)
    assert parse("oke nex mulai", wake_word=True) == ("resume", None)
    for text in ("berhenti", "stop", "mulai", "Mulai!", "nex berhenti sebentar", "nex mulai dari awal"):
        assert parse(text, wake_word=True) is None


@pytest.mark.parametrize("text,want", [
    ("nex batal", ("undo", None)), ("NEX, batalkan.", ("undo", None)), ("oke nex salah slide", ("undo", None)),
    ("batal", None), ("salah slide", None), ("nex acaranya batal", None),
])
def test_undo_with_wake_word(text, want):
    """Undo follows the wake-word rule like every other command."""
    assert parse(text, wake_word=True) == want
