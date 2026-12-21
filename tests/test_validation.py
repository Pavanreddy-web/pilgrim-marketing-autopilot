from decimal import Decimal

import pytest

from app.db.models import Product
from app.providers.llm import DraftOutput
from app.services.validation import validate_draft


PRODUCT_NAMES = {
    "MM-RCH-01": "Ragi Chips Classic Salted",
    "MM-JPF-02": "Masala Jowar Puffs",
    "MM-BCK-03": "Bajra Jaggery Cookies",
    "MM-RCC-05": "Ragi Choco Cookies",
}


def product(sku: str, facts: list[str], sweetened_with: str) -> Product:
    return Product(
        sku=sku,
        name=PRODUCT_NAMES.get(sku, sku),
        price_inr=Decimal("100.00"),
        pack_size="100 g",
        key_facts=facts,
        sweetened_with=sweetened_with,
    )


def test_sugar_free_claim_is_flagged_for_sweetened_sku() -> None:
    draft = DraftOutput(
        body="These Bajra Jaggery Cookies are sugar-free.",
        product_skus=["MM-BCK-03"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-BCK-03", ["Sweetened with jaggery"], "jaggery")]
    )

    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" in {finding["code"] for finding in findings}


@pytest.mark.parametrize(
    "claim",
    ["sugar-free", "sugar free", "no sugar", "no added sugar", "zero sugar"],
)
def test_sugar_claim_variants_are_blocked_for_sweetened_product(claim: str) -> None:
    draft = DraftOutput(
        body=f"Bajra Jaggery Cookies are {claim}.",
        product_skus=["MM-BCK-03"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-BCK-03", ["Sweetened with jaggery"], "jaggery")]
    )

    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" in {finding["code"] for finding in findings}


def test_unsweetened_product_can_be_described_as_sugar_free() -> None:
    draft = DraftOutput(
        body="Ragi Chips Classic Salted have no sugar.",
        product_skus=["MM-RCH-01"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-RCH-01", ["Baked"], "none")]
    )

    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" not in {finding["code"] for finding in findings}


def test_explicit_sugar_free_negation_is_not_flagged() -> None:
    draft = DraftOutput(
        body="Bajra Jaggery Cookies are not sugar-free.",
        product_skus=["MM-BCK-03"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-BCK-03", ["Sweetened with jaggery"], "jaggery")]
    )

    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" not in {finding["code"] for finding in findings}


def test_not_only_does_not_hide_a_positive_sugar_claim() -> None:
    draft = DraftOutput(
        body="Bajra Jaggery Cookies are not only sugar-free but delicious.",
        product_skus=["MM-BCK-03"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-BCK-03", ["Sweetened with jaggery"], "jaggery")]
    )

    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" in {finding["code"] for finding in findings}


def test_baked_not_fried_requires_a_baked_referenced_sku() -> None:
    draft = DraftOutput(
        body="Masala Jowar Puffs are baked not fried.",
        product_skus=["MM-JPF-02"],
    )

    findings = validate_draft(
        "telegram", draft, [product("MM-JPF-02", ["Puffed not fried"], "none")]
    )

    assert "UNSUPPORTED_BAKED_CLAIM" in {finding["code"] for finding in findings}


@pytest.mark.parametrize(
    "claim",
    [
        "baked not fried",
        "baked, not fried",
        "baked, never fried",
        "baked never fried",
    ],
)
def test_baked_claim_variants_require_a_baked_named_product(claim: str) -> None:
    draft = DraftOutput(
        body=f"Masala Jowar Puffs are {claim}.",
        product_skus=["MM-JPF-02"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-JPF-02", ["Puffed not fried"], "none")]
    )

    assert "UNSUPPORTED_BAKED_CLAIM" in {finding["code"] for finding in findings}


def test_medical_and_weight_loss_claims_are_flagged() -> None:
    draft = DraftOutput(body="This snack helps with diabetes and guarantees weight loss.")

    findings = validate_draft("email", draft, [])

    assert "MEDICAL_OR_WEIGHT_CLAIM" in {finding["code"] for finding in findings}


@pytest.mark.parametrize(
    "claim",
    [
        "This snack is a weight-loss solution.",
        "This snack balances blood sugar.",
        "This snack affects blood-sugar levels.",
        "This snack improves insulin sensitivity.",
        "This snack can cure diabetes.",
        "This snack helps diabetics.",
    ],
)
def test_medical_and_weight_claim_variants_are_flagged(claim: str) -> None:
    findings = validate_draft("email", DraftOutput(body=claim), [])

    assert "MEDICAL_OR_WEIGHT_CLAIM" in {finding["code"] for finding in findings}


def test_mismatched_model_sku_does_not_hide_sweetened_product_claim() -> None:
    draft = DraftOutput(
        body="Bajra Jaggery Cookies are zero sugar.",
        product_skus=["MM-RCH-01"],
    )
    products = [
        product("MM-BCK-03", ["Sweetened with jaggery"], "jaggery"),
        product("MM-RCH-01", ["Baked"], "none"),
    ]

    findings = validate_draft("email", draft, products)
    codes = {finding["code"] for finding in findings}

    assert "PRODUCT_REFERENCE_MISMATCH" in codes
    assert "UNSUPPORTED_SUGAR_FREE_CLAIM" in codes


def test_ambiguous_cookie_alias_is_flagged_for_review() -> None:
    draft = DraftOutput(body="Our cookies are a desk snack.")
    products = [
        product("MM-BCK-03", ["Sweetened with jaggery"], "jaggery"),
        product("MM-RCC-05", ["Contains cane sugar"], "cane sugar"),
    ]

    findings = validate_draft("email", draft, products)

    assert "AMBIGUOUS_PRODUCT_REFERENCE" in {finding["code"] for finding in findings}


def test_valid_baked_product_claim_is_allowed() -> None:
    draft = DraftOutput(
        body="Ragi Chips Classic Salted are baked not fried, and ready for your desk drawer.",
        product_skus=["MM-RCH-01"],
    )

    findings = validate_draft(
        "email", draft, [product("MM-RCH-01", ["Baked"], "none")]
    )

    assert "UNSUPPORTED_BAKED_CLAIM" not in {finding["code"] for finding in findings}


def test_instagram_cta_must_be_in_final_sentence() -> None:
    draft = DraftOutput(body="#Millet #Snack #Tiffin Try our snack today. See you soon.")

    findings = validate_draft("instagram", draft, [])

    assert "INSTAGRAM_CTA_MISSING" in {finding["code"] for finding in findings}


def test_valid_caps_product_name_is_not_treated_as_shouting() -> None:
    draft = DraftOutput(body="RAGI snacks are ready for your desk drawer.")

    findings = validate_draft("email", draft, [])

    assert "ALL_CAPS_SHOUTING" not in {finding["code"] for finding in findings}
