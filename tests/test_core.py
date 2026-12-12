"""Core behaviour tests: normalisation, classification, dedup, search, auth."""
from __future__ import annotations

import os

os.environ.setdefault("DATABASE_URL", "postgresql+psycopg2://postgres@/marsad?host=/tmp/marsad-test&port=5433")

import pytest

from app.arabic import clean_title, normalize, search_tokens, strip_html
from app.classifier import classify
from app.dedup import headline_similarity, title_signature
from app.taxonomy import SEED_KEYWORDS


def keywords():
    return [dict(k, is_active=True) for k in SEED_KEYWORDS]


def test_normalisation_handles_arabic_variants():
    assert normalize("غَرِيقٌ") == "غريق"
    assert normalize("إدكو") == normalize("ادكو")
    assert normalize("ترعة") == normalize("ترعه")


def test_title_suffix_is_removed():
    assert clean_title("انتشال جثة غريق من مياه النيل - اليوم السابع") == "انتشال جثة غريق من مياه النيل"


def test_search_tokens_include_stems():
    assert "غريق" in search_tokens("الغريق")
    assert "نيل" in search_tokens("بالنيل")


def test_drowning_is_critical():
    result = classify(
        "مصرع شاب غرقا في نهر النيل بالمعادي",
        "انتشلت قوات الإنقاذ النهري جثة الشاب من مياه النيل.",
        keywords(),
    )
    assert result.relevant and result.is_incident
    assert result.importance == "critical"
    assert result.governorate == "القاهرة"


def test_non_egyptian_story_is_rejected():
    result = classify(
        "المغرب يفند اتهامات الجزائر بشأن تلوث المياه",
        "قال مسؤول مغربي إن تلوث المياه في السدود مبالغ فيه.",
        keywords(),
    )
    assert not result.relevant


def test_announcement_is_not_an_incident():
    result = classify(
        "ندوة عن التنمية المستدامة بحضور وزير البيئة",
        "أكد وزير البيئة خلال ندوة أن الوزارة تتبنى خطة للتنمية المستدامة.",
        keywords(),
    )
    assert not result.relevant or not result.is_incident


def test_place_is_never_invented():
    result = classify("غرق شاب في نهر النيل", "انتشال جثة غريق من مياه النيل", keywords())
    assert result.water_body == "نهر النيل"
    assert result.governorate is None


def test_similar_headlines_are_grouped():
    score = headline_similarity(
        "انقلاب قارب صيد في نهر النيل بالمعادي.. وانتشال الضحايا",
        "مصرع 3 شباب غرقا إثر انقلاب قارب صيد في نهر النيل بالمعادى",
    )
    assert score >= 0.55


def test_different_events_are_not_grouped():
    score = headline_similarity(
        "ضبط أطنان أسمدة مخالفة في البحيرة",
        "غرق شاب في ترعة بالمنوفية",
    )
    assert score < 0.4


def test_signature_ignores_noise_words():
    sig = title_signature("عاجل | غرق شاب في النيل")
    assert "عاجل" not in sig and "غرق" in sig
