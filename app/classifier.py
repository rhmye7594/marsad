"""Arabic news classification engine.

Given a title and whatever text the source publishes, the engine decides:

* whether the item falls inside the mandate of the Environmental and Waterways
  Police at all (relevance),
* which incident type it describes,
* which categories it belongs to (a single item can carry several),
* the governorate and the water body *when they are stated in the text*,
* an alert level, and a confidence score the reviewer can filter on.

It never fills a gap with a guess. If the text does not name a place, the
governorate stays ``None`` and the UI prints "غير متاح".
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional

from .arabic import contains_phrase, first_sentences, normalize
from .taxonomy import (
    CRITICAL_SIGNALS,
    GOVERNORATES,
    INCIDENT_TYPE_LEVEL,
    INCIDENT_TYPE_LABELS,
    LAKE_CATEGORY,
    NON_INCIDENT_MARKERS,
    POLICE_SIGNALS,
    SENSATIONAL_MARKERS,
    UPDATE_MARKERS,
    URGENT_SIGNALS,
    WATER_BODIES,
)


@dataclass
class Classification:
    relevant: bool = False
    relevance: float = 0.0
    incident_type: str = "other"
    categories: list[dict] = field(default_factory=list)
    matched_keywords: list[str] = field(default_factory=list)
    governorate: Optional[str] = None
    water_body: Optional[str] = None
    location_text: Optional[str] = None
    importance: str = "normal"
    importance_score: float = 0.0
    confidence: float = 0.0
    summary: str = ""
    is_incident: bool = False
    is_update: bool = False
    low_confidence: bool = False


# ---------------------------------------------------------------------------
# Incident type rules, highest priority first. Each rule: (type, phrases)
# ---------------------------------------------------------------------------
_TYPE_RULES: list[tuple[str, list[str]]] = [
    ("boat_capsize", [
        "انقلاب قارب", "انقلاب مركب", "انقلاب لانش", "انقلاب عوامة", "انقلب المركب",
        "غرق مركب", "غرق قارب", "غرق لانش", "انقلاب في النهر", "انقلاب بالمركب",
        "مركب صيد غرق", "قارب صيد غرق", "انقلاب مركب صيد", "غرق مركب صيد",
    ]),
    ("body_found", [
        "انتشال جثة", "انتشال جثمان", "العثور على جثة", "العثور على جثمان", "جثة طافية",
        "جثمان طافي", "جثة مجهولة", "جثامين", "العثور على جثامين", "انتشال غريق",
    ]),
    ("drowning", [
        "غرق", "غريق", "غرقى", "غرقا", "غرقت", "مصرع", "غرق شاب", "غرق طفل",
        "غرق شخص", "غرق 3", "غرق شقيقين", "غرق صياد",
    ]),
    ("fish_dieoff", ["نفوق أسماك", "أسماك نافقة", "نفقت الأسماك", "نفوق سمكي", "موت الأسماك"]),
    ("pollution", [
        "بقعة زيت", "بقعة زيتية", "تسريب زيت", "تسرب زيت",
        "تلوث", "ملوث", "مياه ملوثة", "صرف صحي", "صرف مباشر", "مخلفات صناعية",
        "تسريب زيت", "بقع زيتية", "ردم بالمخلفات", "مخلفات صلبة",
    ]),
    ("fertilizer_seizure", [
        "أسمدة", "اسمدة", "مخصبات", "شكائر أسمدة", "مخزن أسمدة", "محل أسمدة", "أسمدة مخالفة",
    ]),
    ("vet_drugs_seizure", [
        "أدوية بيطرية", "ادوية بيطرية", "مستحضرات بيطرية", "صيدلية بيطرية", "لقاحات بيطرية",
        "أدوية منتهية الصلاحية", "أدوية مهربة",
    ]),
    ("illegal_fishing", [
        "صيد مخالف", "الصيد الجائر", "صيد جائر", "صيد بالكهرباء", "صيد كهربائي",
        "صيد بالسموم", "شباك مخالفة", "موسم الحظر", "الصيد في موسم الحظر", "صيد بدون ترخيص",
    ]),
    ("fishermen_arrest", [
        "ضبط صياد", "ضبط صيادين", "القبض على صياد", "صيادين مخالفين", "مراكب صيد مخالفة",
        "تحفظ على مراكب", "ضبط مركب صيد",
    ]),
    ("nile_encroachment", [
        "تعد على النيل", "تعديات على النيل", "تعديات على مجرى النيل", "ردم النيل",
        "بناء على ضفاف النيل", "إزالة تعديات على النيل", "ازالة تعديات على النيل",
        "تعديات على ضفاف النيل", "تعديات على النهر", "تعد على مجرى النيل",
    ]),
    ("canal_encroachment", [
        "تعد على ترعة", "تعديات على الترع", "تعديات على المصارف", "ردم ترعة", "ردم مصرف",
        "تعديات على الترع والمصارف", "إزالة تعديات على ترعة", "تعد على مصرف",
        "تعد بالردم", "حالة تعد", "حالات تعد", "تعديات بالردم",
    ]),
    ("rescue", [
        "إنقاذ نهري", "انقاذ نهري", "عملية إنقاذ", "قوات الإنقاذ", "انتشال",
        "البحث عن غريق", "البحث عن مفقود", "الغطاسون", "إنقاذ غريق", "انقاذ غريق",
    ]),
    ("lake_incident", [
        "بحيرة البرلس", "بحيرة إدكو", "بحيرة ادكو", "بحيرة مريوط", "بحيرة قارون",
        "بحيرة ناصر", "بحيرات الريان", "غرق في بحيرة", "حادث في بحيرة",
    ]),
    ("police_activity", [
        "شرطة البيئة والمسطحات", "شرطة المسطحات", "المسطحات المائية", "شرطة البيئة",
        "حملة", "حملات", "ضبط", "تمكنت", "مديرية الأمن",
    ]),
]

# The mandate is Egypt only. An item has to carry an Egyptian signal, and a
# neighbouring-country story that merely shares the keyword is dropped.
EGYPT_MARKERS = [
    "مصر", "مصري", "المصرية", "المصريين", "بالجنيه", "الجنيه المصري", "الدلتا", "الصعيد",
    "وزارة الموارد المائية والري", "وزارة الري", "وزير الري", "وزير الموارد المائية",
    "المجاري المائية", "وزارة البيئة", "شرطة البيئة والمسطحات",
    "شرطة المسطحات", "جهاز حماية البيئة", "مجلس النواب المصري", "الداخلية المصرية",
    "النيابة العامة", "المحافظ", "مديرية الأمن", "الوادي الجديد",
]
FOREIGN_MARKERS = [
    "المغرب", "المغربي", "الجزائر", "الجزائري", "تونس", "التونسي", "ليبيا", "الليبي",
    "السعودية", "السعودي", "الإمارات", "الامارات", "الكويت", "قطر", "البحرين", "عمان",
    "الأردن", "الاردن", "لبنان", "سوريا", "العراق", "فلسطين", "غزة", "تركيا", "التركي",
    "السودان", "اليمن", "موريتانيا", "إيران", "ايران", "الفرات", "دجلة", "بحيرة وان",
    "أذربيجان", "اذربيجان", "الهند", "باكستان", "أفريقيا",
]
EGYPT_SPECIFIC_WATER = {
    "بحيرة قارون", "بحيرة البرلس", "بحيرة إدكو", "بحيرة مريوط", "بحيرة ناصر",
    "ترعة الإسماعيلية", "ترعة المريوطية", "ترعة النوبارية", "مصرف الرهاوي",
    "بحر يوسف", "السد العالي", "بحيرات الريان",
}
# Items that look relevant only because a place name matched: traffic crimes in a
# governorate that carries a water word, and heritage/tourism pieces that mention
# a lake or a submerged temple.
TRAFFIC_MARKERS = [
    "دهس", "تصادم", "ميكروباص", "سيارة نقل", "حادث مروري", "سائق", "دراجة نارية",
    "توك توك", "أوتوبيس", "اتوبيس", "طريق دولي", "طريق سريع", "عجلة",
]
TOURISM_MARKERS = [
    "رحلات", "سياح", "سياحية", "سفاري", "معبد", "آثار", "اثار", "متحف", "زوار",
    "علامة فارقة", "عاما على", "ذكرى", "مشروع قومي", "تنمية سياحية", "مزار",
]
VICTIM_WORDS = [
    "شاب", "طفل", "شخص", "جثة", "جثمان", "صياد", "مواطن", "ضحايا", "طالب", "مسن",
    "سيدة", "بحار", "غريق", "مفقود", "مصاب", "أشخاص", "اشخاص",
]

INCIDENT_VERBS = [
    "غرق", "غريق", "انقلاب", "انتشال", "ضبط", "إزالة", "ازالة", "القبض", "قبض",
    "العثور", "نفوق", "تلوث", "إصابة", "اصابة", "مصرع", "وفاة", "إنقاذ", "انقاذ",
    "تحفظ", "مصادرة", "حريق", "أحبط", "احبط", "تحرير محضر", "غرامة", "مفقود",
]

# Some incident types are only true when the text also shows enforcement.
_REQUIRED_SIGNALS: dict[str, list[list[str]]] = {
    "fertilizer_seizure": [["ضبط", "أحبط", "احبط", "مصادرة", "تحفظ", "حملة", "محضر", "مخالف"]],
    "vet_drugs_seizure": [["ضبط", "أحبط", "احبط", "مصادرة", "تحفظ", "حملة", "محضر", "مخالف"]],
    "nile_encroachment": [["تعد", "إزالة", "ازالة", "ردم", "إزالة تعديات"]],
    "canal_encroachment": [["تعد", "إزالة", "ازالة", "ردم"]],
    "illegal_fishing": [["مخالف", "جائر", "حظر", "ضبط", "قبض", "شباك"]],
    "fishermen_arrest": [["ضبط", "قبض", "تحفظ", "محضر"]],
}

_CATEGORY_RULES: list[tuple[str, list[str], float]] = [
    ("drowning_rescue", ["غرق", "غريق", "إنقاذ نهري", "انقاذ نهري", "انتشال", "البحث عن غريق"], 0.9),
    ("bodies_found", ["جثة", "جثمان", "جثامين", "وفاة", "مصرع", "مفقود"], 0.85),
    ("boat_capsize", ["انقلاب قارب", "انقلاب مركب", "غرق مركب", "غرق قارب", "انقلاب لانش"], 0.9),
    ("nile_incidents", ["نهر النيل", "النيل", "حادث نهري", "حوادث النيل"], 0.75),
    ("nile_encroachment", ["تعديات على النيل", "تعد على النيل", "ردم النيل", "ضفاف النيل"], 0.85),
    ("canal_encroachment", ["ترعة", "مصرف", "ترع", "مصارف"], 0.7),
    ("fishing_violations", ["صيد مخالف", "الصيد الجائر", "صيد جائر", "شباك مخالفة", "موسم الحظر"], 0.85),
    ("fishermen_arrests", ["ضبط صياد", "صيادين مخالفين", "القبض على صياد"], 0.8),
    ("fertilizer", ["أسمدة", "اسمدة", "مخصبات"], 0.85),
    ("vet_drugs", ["أدوية بيطرية", "ادوية بيطرية", "مستحضرات بيطرية"], 0.85),
    ("pollution", ["تلوث", "صرف صحي", "مخلفات صناعية", "تسريب زيت", "مياه ملوثة"], 0.8),
    ("fish_dieoff", ["نفوق أسماك", "أسماك نافقة", "نفوق سمكي"], 0.9),
    ("lakes_incidents", ["بحيرة", "بحيرات", "البحيرات"], 0.6),
    ("police_news", ["شرطة البيئة والمسطحات", "شرطة المسطحات", "المسطحات المائية", "شرطة البيئة"], 0.8),
]

# Arabic attaches prepositions to the word: "بالمعادي" = ب + المعادي. Place
# matching therefore allows one leading preposition before the place name.
_PLACE_RE_TEMPLATE = r"(?<![\w\u0600-\u06FF])(?:وبال|فبال|بال|كال|لل|وال|فال|و|ف|ب|ل|ك)?{needle}(?![\w\u0600-\u06FF])"


def _place_regex(needle: str) -> re.Pattern[str]:
    return re.compile(_PLACE_RE_TEMPLATE.format(needle=re.escape(needle)))


def _find_place(norm_text: str, mapping: dict[str, list[str]]) -> Optional[tuple[str, str]]:
    """Return (canonical name, matched surface form) for the first place found."""
    best: Optional[tuple[int, str, str]] = None
    for canonical, variants in mapping.items():
        for variant in variants:
            needle = normalize(variant)
            if not needle:
                continue
            match = _place_regex(needle).search(norm_text)
            if match is None:
                continue
            idx = match.start()
            # prefer the earliest mention, then the longest variant
            key = (idx, -len(needle))
            if best is None or key < best[0]:
                best = (key, canonical, variant)  # type: ignore[arg-type]
    if best is None:
        return None
    return best[1], best[2]


def _count_signals(norm_text: str, signals: Iterable[str]) -> int:
    hits = 0
    for signal in signals:
        if contains_phrase(norm_text, signal):
            hits += 1
    return hits


def _match_keywords(norm_text: str, keywords: list[dict]) -> tuple[list[str], float, list[str]]:
    """Return (matched keyword terms, weighted score, hinted categories)."""
    matched: list[str] = []
    hints: list[str] = []
    score = 0.0
    for kw in keywords:
        if not kw.get("is_active", True):
            continue
        forms = [kw["term"], *(kw.get("synonyms") or [])]
        hit = any(contains_phrase(norm_text, form) for form in forms)
        if not hit:
            continue
        matched.append(kw["term"])
        score += float(kw.get("weight") or 1.0)
        hint = kw.get("category_hint")
        if hint and hint not in hints:
            hints.append(hint)
    return matched, score, hints


def classify(
    title: str,
    description: str = "",
    keywords: Optional[list[dict]] = None,
    *,
    relevance_threshold: float = 0.30,
) -> Classification:
    keywords = keywords or []
    title_norm = normalize(title)
    body_norm = normalize(description or "")
    norm_text = f"{title_norm} {body_norm}".strip()

    result = Classification()
    if not norm_text:
        return result

    matched, score, hints = _match_keywords(norm_text, keywords)
    title_matched, title_score, _ = _match_keywords(title_norm, keywords)

    gov = _find_place(norm_text, GOVERNORATES)
    water = _find_place(norm_text, WATER_BODIES)
    if gov:
        result.governorate = gov[0]
    if water:
        result.water_body = water[0]

    # ---- Egypt gate ----------------------------------------------------
    egypt_hits = _count_signals(norm_text, EGYPT_MARKERS)
    foreign_hits = _count_signals(norm_text, FOREIGN_MARKERS)
    # The Nile is written about in Sudan and South Sudan too, so on its own it
    # only counts when the item carries no foreign marker (checked below).
    egypt_water = bool(water and (water[0] in EGYPT_SPECIFIC_WATER or water[0] == "نهر النيل"))
    has_egypt_signal = bool(gov) or egypt_hits > 0 or egypt_water
    # A foreign story that happens to share the keyword is not in the mandate.
    # One foreign marker is tolerated only when an Egyptian signal is explicit.
    if foreign_hits >= 2 or (foreign_hits == 1 and egypt_hits == 0 and not egypt_water):
        result.relevance = 0.0
        return result
    if not has_egypt_signal:
        result.relevance = 0.0
        return result

    critical_hits = _count_signals(norm_text, CRITICAL_SIGNALS)
    urgent_hits = _count_signals(norm_text, URGENT_SIGNALS)
    police_hits = _count_signals(norm_text, POLICE_SIGNALS)
    non_incident = _count_signals(norm_text, NON_INCIDENT_MARKERS)

    # ---- incident type -------------------------------------------------
    incident_type = "other"
    type_hits = 0

    # co-occurrence rules: the same incident described with different wording
    fish_words = ("أسماك", "اسماك", "سمك", "سمكي")
    if contains_phrase(norm_text, "نفوق") and any(contains_phrase(norm_text, w) for w in fish_words):
        incident_type = "fish_dieoff"
        type_hits = 2

    for type_slug, phrases in _TYPE_RULES:
        if type_hits:
            break
        hits = sum(1 for p in phrases if contains_phrase(norm_text, p))
        if hits:
            incident_type = type_slug
            type_hits = hits
            break

    # a rescue or a lake incident only counts when water is actually named
    if incident_type == "rescue" and not water:
        incident_type = "other"
        type_hits = 0
    if incident_type == "lake_incident" and not water:
        incident_type = "other"
        type_hits = 0

    # enforcement types need the enforcement verb, not just the noun
    required = _REQUIRED_SIGNALS.get(incident_type)
    if required:
        if not any(_count_signals(norm_text, group) for group in required):
            incident_type = "other"
            type_hits = 0

    # pollution wins over a boat accident unless a real capsize phrase is there
    capsize_strong = any(
        contains_phrase(norm_text, p)
        for p in ("انقلاب قارب", "انقلاب مركب", "غرق مركب", "غرق قارب", "انقلاب لانش", "انقلاب عوامة")
    )
    pollution_strong = any(
        contains_phrase(norm_text, p)
        for p in ("بقعة زيت", "تسريب زيت", "تسرب زيت", "تلوث", "نفوق أسماك", "مياه ملوثة")
    )
    # the headline is the reliable signal: a body blurb can mention a rescue
    title_pollution = any(
        contains_phrase(title_norm, p)
        for p in ("بقعة زيت", "تسريب زيت", "تسرب زيت", "تلوث", "نفوق", "مياه ملوثة", "مخلفات")
    )
    title_capsize = any(
        contains_phrase(title_norm, p)
        for p in ("انقلاب قارب", "انقلاب مركب", "غرق مركب", "غرق قارب", "انقلاب لانش", "انقلاب عوامة")
    )
    if (pollution_strong and not capsize_strong) or (title_pollution and not title_capsize):
        incident_type = "fish_dieoff" if contains_phrase(norm_text, "نفوق") else "pollution"
        type_hits = 2

    # a named lake with no other incident signal is lake news
    if incident_type in ("lake_incident", "other") and water and water[0] in LAKE_CATEGORY:
        incident_type = "lake_news" if (critical_hits + urgent_hits) == 0 else incident_type

    # ---- relevance -----------------------------------------------------
    relevance = 0.0
    if score:
        relevance += min(0.75, score / 4.0)
    if title_score:
        relevance += min(0.2, title_score / 6.0)
    contextual = 0.0
    if water and (critical_hits or urgent_hits):
        contextual += 0.35
    if police_hits:
        contextual += 0.2
    relevance = min(1.0, relevance + contextual)
    result.relevance = round(relevance, 3)
    result.relevant = relevance >= relevance_threshold
    if not result.relevant:
        return result

    # traffic crimes and tourism/heritage pieces are not incidents of this mandate
    traffic_hits = _count_signals(norm_text, TRAFFIC_MARKERS)
    tourism_hits = _count_signals(norm_text, TOURISM_MARKERS)
    victim_hits = _count_signals(norm_text, VICTIM_WORDS)
    force_normal = False
    if traffic_hits and incident_type in ("other", "police_activity", "lake_incident", "lake_news"):
        incident_type = "other"
        type_hits = 0
        force_normal = True
    if tourism_hits and victim_hits == 0:
        incident_type = "lake_news" if (water and water[0] in LAKE_CATEGORY) else "other"
        type_hits = 0
        force_normal = True

    result.matched_keywords = matched or (["إشارات حادث نهري"] if contextual else [])
    result.incident_type = incident_type
    verb_hits = _count_signals(norm_text, INCIDENT_VERBS)
    if force_normal:
        verb_hits = 0
    if tourism_hits and victim_hits == 0:
        verb_hits = 0
    result.is_incident = verb_hits > 0 and not (
        non_incident >= 3 and critical_hits == 0 and urgent_hits == 0
    )

    # ---- categories ----------------------------------------------------
    cats: dict[str, float] = {}
    for slug, phrases, conf in _CATEGORY_RULES:
        hits = sum(1 for p in phrases if contains_phrase(norm_text, p))
        if hits:
            cats[slug] = min(0.95, conf + 0.03 * (hits - 1))
    for hint in hints:
        cats[hint] = max(cats.get(hint, 0.0), 0.6)
    if water and water[0] in LAKE_CATEGORY:
        cats[LAKE_CATEGORY[water[0]]] = max(cats.get(LAKE_CATEGORY[water[0]], 0.0), 0.85)
    if not cats:
        cats["other_related"] = 0.4
    result.categories = [
        {"slug": slug, "confidence": round(conf, 2)}
        for slug, conf in sorted(cats.items(), key=lambda kv: -kv[1])
    ]

    # ---- importance ----------------------------------------------------
    base_level = INCIDENT_TYPE_LEVEL.get(incident_type, "normal")
    importance_score = 0.0
    if critical_hits:
        importance_score += min(60.0, 18.0 * critical_hits)
    if urgent_hits:
        importance_score += min(25.0, 6.0 * urgent_hits)
    if police_hits:
        importance_score += 8.0
    if title_matched:
        importance_score += 10.0
    if non_incident and not critical_hits:
        importance_score -= 20.0

    if critical_hits and (base_level == "critical" or importance_score >= 30):
        importance = "critical"
    elif base_level == "critical" and critical_hits:
        importance = "critical"
    elif base_level == "urgent" or importance_score >= 12:
        importance = "urgent"
    else:
        importance = "normal"
    if importance != "critical" and not result.is_incident:
        importance = "normal"
    if force_normal:
        importance = "normal"
        result.is_incident = False
    result.importance = importance
    result.importance_score = round(max(0.0, importance_score), 1)

    # ---- confidence ----------------------------------------------------
    confidence = 0.30
    confidence += min(0.30, 0.08 * len(matched))
    if title_matched:
        confidence += 0.10
    if water:
        confidence += 0.08
    if gov:
        confidence += 0.07
    if type_hits >= 2:
        confidence += 0.08
    if non_incident and not critical_hits:
        confidence -= 0.15
    result.confidence = round(min(0.95, max(0.15, confidence)), 2)
    result.low_confidence = result.confidence < 0.5

    # ---- summary and update detection ----------------------------------
    result.summary = first_sentences(description or "")
    update_hits = _count_signals(norm_text, UPDATE_MARKERS)
    result.is_update = update_hits >= 2 and bool(SENSATIONAL_MARKERS and True)
    return result


def label_for(slug: str) -> str:
    return INCIDENT_TYPE_LABELS.get(slug, slug)
