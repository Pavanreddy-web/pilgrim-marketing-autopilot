import re
from dataclasses import dataclass

from app.db.models import Product
from app.providers.llm import DraftOutput

WORD_PATTERN = re.compile(r"\b[\w'-]+\b", re.UNICODE)
HASHTAG_PATTERN = re.compile(r"(?<!\w)#\w+")
# This counts common emoji code points, not grapheme clusters; skin-tone ZWJ sequences may overcount.
EMOJI_PATTERN = re.compile(
    r"(?:[\U0001F1E6-\U0001F1FF]{2}|"
    r"[\U0001F300-\U0001FAFF\u2600-\u27BF](?:\uFE0F)?"
    r"(?:\u200D[\U0001F300-\U0001FAFF\u2600-\u27BF](?:\uFE0F)?)*)"
)
PRODUCT_ALIASES = {
    "MM-RCH-01": ("ragi chips", "classic salted chips", "chips"),
    "MM-JPF-02": ("jowar puffs", "masala puffs", "puffs"),
    "MM-BCK-03": ("jaggery cookies", "bajra cookies", "cookies"),
    "MM-FMX-04": ("foxtail breakfast mix", "breakfast mix"),
    "MM-RCC-05": ("ragi choco cookies", "choco cookies", "cookies"),
    "MM-MXN-06": ("millet namkeen mix", "namkeen mix"),
    "MM-KDS-07": ("kids tiffin pack", "tiffin pack"),
    "MM-GFT-08": ("sankranti gift box", "gift box"),
}
FORBIDDEN_TERMS = (
    "guilt-free",
    "superfood",
    "miracle",
    "detox",
    "clean eating",
)
MEDICAL_TERMS = re.compile(
    r"\b(?:cure|cures|curing|treat|treats|treatment|prevent|prevents|prevention|"
    r"heal|heals|healing|diabetes|diabetics?|pcos|cholesterol|hypertension|blood[\s-]+pressure|"
    r"heart[\s-]+disease|cancer|obesity|weight[\s-]+loss|lose[\s-]+weight|"
    r"burn[\s-]+fat|slim[\s-]+down|regrow[\s-]+hair|hair[\s-]+regrowth|"
    r"balances?[\s-]+blood[\s-]+sugar|blood[\s-]+sugar|"
    r"insulin[\s-]+sensitivity)\b",
    re.IGNORECASE,
)
CONDITION_CLAIM = re.compile(
    r"\b(?:helps?|supports?|reduces?|lowers?|manages?)\s+"
    r"(?:\w+\s+){0,3}(?:disease|condition|symptoms?)\b",
    re.IGNORECASE,
)
SOFT_CTA = re.compile(
    r"\b(?:try|explore|save|tell us|let us know|take a look|shop|discover|"
    r"give it a go|which would you choose|what do you think)\b",
    re.IGNORECASE,
)
OFFER_CTA = re.compile(
    r"\b(?:offer|combo|free shipping|save|discount|shop|order|try|available|"
    r"restock|grab|pick up)\b",
    re.IGNORECASE,
)
SUGAR_CLAIM = re.compile(
    r"\b(?:sugar[\s-]*free|no[\s-]+(?:added[\s-]+)?sugar|zero[\s-]+sugar)\b",
    re.IGNORECASE,
)
BAKED_CLAIM = re.compile(
    r"\bbaked[,\s]+(?:not|never)[,\s]+fried\b",
    re.IGNORECASE,
)
NEGATION_PREFIX = re.compile(
    r"\b(?:not|never|doesn't|does\s+not|don't|do\s+not|"
    r"isn't|is\s+not|aren't|are\s+not)\s+(?!(?:only|just|merely)\s)"
    r"(?:\w+[\w'-]*\s+){0,1}$",
    re.IGNORECASE,
)
ALLOWED_CAPS_WORDS = {"BAJRA", "FSSAI", "JOWAR", "RAGI", "UPI"}


@dataclass(frozen=True)
class ValidationFinding:
    code: str
    severity: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {"code": self.code, "severity": self.severity, "message": self.message}


def _normalize_phrase(value: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+", " ", value.casefold())).strip()


def products_mentioned(body: str, products: list[Product]) -> tuple[list[str], list[str]]:
    normalized_body = f" {_normalize_phrase(body)} "
    alias_matches: dict[str, set[str]] = {}
    for product in products:
        aliases = {
            _normalize_phrase(product.name),
            *(
                _normalize_phrase(alias)
                for alias in PRODUCT_ALIASES.get(product.sku, ())
            ),
        }
        for alias in aliases:
            if alias and f" {alias} " in normalized_body:
                alias_matches.setdefault(alias, set()).add(product.sku)

    if any(len(alias.split()) > 1 for alias in alias_matches):
        alias_matches = {
            alias: skus
            for alias, skus in alias_matches.items()
            if len(alias.split()) > 1
        }
    mentioned_skus = sorted(
        {sku for skus in alias_matches.values() for sku in skus}
    )
    ambiguous_aliases = sorted(
        alias for alias, skus in alias_matches.items() if len(skus) > 1
    )
    return mentioned_skus, ambiguous_aliases


def _is_explicitly_negated(text: str, match_start: int) -> bool:
    sentence_start = max(
        text.rfind(".", 0, match_start),
        text.rfind("!", 0, match_start),
        text.rfind("?", 0, match_start),
        text.rfind("\n", 0, match_start),
    ) + 1
    return bool(NEGATION_PREFIX.search(text[sentence_start:match_start]))


def validate_draft(
    channel: str,
    draft: DraftOutput,
    products: list[Product],
) -> list[dict[str, str]]:
    findings: list[ValidationFinding] = []
    body = draft.body.strip()
    products_by_sku = {product.sku: product for product in products}
    mentioned_skus, ambiguous_aliases = products_mentioned(body, products)
    referenced_products = [products_by_sku[sku] for sku in mentioned_skus]
    provided_skus = set(draft.product_skus)

    def add(code: str, message: str, severity: str = "error") -> None:
        findings.append(ValidationFinding(code, severity, message))

    for term in FORBIDDEN_TERMS:
        for match in re.finditer(re.escape(term), body, re.IGNORECASE):
            if not _is_explicitly_negated(body, match.start()):
                add("FORBIDDEN_BRAND_TERM", f"Draft uses the prohibited phrase “{term}”.")
                break

    medical_matches = list(MEDICAL_TERMS.finditer(body)) + list(
        CONDITION_CLAIM.finditer(body)
    )
    if any(not _is_explicitly_negated(body, match.start()) for match in medical_matches):
        add("MEDICAL_OR_WEIGHT_CLAIM", "Draft contains a prohibited health, disease, or weight-loss claim.")

    if ambiguous_aliases:
        add(
            "AMBIGUOUS_PRODUCT_REFERENCE",
            "A product alias matches multiple catalog products; review the product reference.",
            severity="warning",
        )
    if provided_skus and (not mentioned_skus or provided_skus != set(mentioned_skus)):
        add(
            "PRODUCT_REFERENCE_MISMATCH",
            "The selected product SKU does not match the product named in the draft.",
            severity="warning",
        )

    positive_sugar_claims = [
        match
        for match in SUGAR_CLAIM.finditer(body)
        if not _is_explicitly_negated(body, match.start())
    ]
    if positive_sugar_claims and (
        not referenced_products
        or any(product.sweetened_with.casefold() != "none" for product in referenced_products)
    ):
        add(
            "UNSUPPORTED_SUGAR_FREE_CLAIM",
            "Do not call sweetened products sugar-free; an unlinked claim is also unsupported.",
        )

    positive_baked_claims = [
        match
        for match in BAKED_CLAIM.finditer(body)
        if not _is_explicitly_negated(body, match.start())
    ]
    if positive_baked_claims and (
        not referenced_products
        or any(
            not any("baked" in fact.casefold() for fact in product.key_facts)
            for product in referenced_products
        )
    ):
        add(
            "UNSUPPORTED_BAKED_CLAIM",
            "Baked-not-fried claims require a named product whose catalog facts say it is baked.",
        )

    unknown_skus = sorted(set(draft.product_skus) - products_by_sku.keys())
    if unknown_skus:
        add("UNKNOWN_PRODUCT_SKU", "Draft refers to product SKU(s) not present in the catalog.")
    if any(
        word not in ALLOWED_CAPS_WORDS
        for word in re.findall(r"\b[A-Z]{4,}\b", body)
    ):
        add("ALL_CAPS_SHOUTING", "Avoid all-caps shouting.")
    emoji_count = len(EMOJI_PATTERN.findall(body))
    if emoji_count > 2:
        add("TOO_MANY_EMOJI", "Draft may contain no more than 2 emoji.")
    if len(HASHTAG_PATTERN.findall(body)) > 5:
        add("TOO_MANY_HASHTAGS", "Draft may contain no more than 5 hashtags.")

    word_count = len(WORD_PATTERN.findall(body))
    if channel == "instagram":
        if word_count >= 150:
            add("INSTAGRAM_CAPTION_TOO_LONG", "Instagram captions must be under 150 words.")
        hashtag_count = len(HASHTAG_PATTERN.findall(body))
        if not 3 <= hashtag_count <= 5:
            add("INSTAGRAM_HASHTAG_COUNT", "Instagram captions must contain 3 to 5 hashtags.")
        closing = re.sub(r"(?:\s+#[\w]+){1,5}\s*$", "", body.strip())
        final_sentence = re.split(r"(?<=[.!?])\s+", closing)[-1]
        if not SOFT_CTA.search(final_sentence):
            add("INSTAGRAM_CTA_MISSING", "Instagram captions must end with a soft call to action.")
    elif channel == "linkedin":
        if not 120 <= word_count <= 250:
            add("LINKEDIN_LENGTH", "LinkedIn posts must contain 120 to 250 words.")
        if not re.search(r"\b(?:I|I've|I'm|my|we|our)\b", body):
            add("LINKEDIN_FIRST_PERSON", "LinkedIn posts should use the founder's first-person voice.")
    elif channel == "email":
        if not draft.subject or not draft.subject.strip():
            add("EMAIL_SUBJECT_MISSING", "Email drafts require a subject line.")
        elif len(draft.subject.strip()) >= 50:
            add("EMAIL_SUBJECT_TOO_LONG", "Email subjects must be under 50 characters.")
    elif channel == "telegram":
        if word_count > 80:
            add("TELEGRAM_TOO_LONG", "Telegram messages should be short (80 words or fewer).")
        if not OFFER_CTA.search(body):
            add("TELEGRAM_OFFER_MISSING", "Telegram messages should be offer-led with a clear action.")

    return [finding.as_dict() for finding in findings]
