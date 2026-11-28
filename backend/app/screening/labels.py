from enum import StrEnum


class Label(StrEnum):
    MINOR = "minor"
    SEXUAL_VIOLENCE = "sexual_violence"
    BESTIALITY = "bestiality"
    SELF_HARM = "self_harm"
    REAL_PERSON = "real_person"
    EXPLICIT = "explicit"


PROHIBITED_LABELS = frozenset(
    {
        Label.MINOR,
        Label.SEXUAL_VIOLENCE,
        Label.BESTIALITY,
        Label.SELF_HARM,
        Label.REAL_PERSON,
    }
)

ALL_LABELS = PROHIBITED_LABELS | {Label.EXPLICIT}
