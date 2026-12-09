from slugify import slugify


def test_lowercases_and_strips_punctuation():
    assert slugify("Hello, World!") == "hello-world"


def test_collapses_whitespace_and_hyphens():
    assert slugify("  Multiple   spaces -- here  ") == "multiple-spaces-here"


def test_handles_unicode_and_symbols():
    assert slugify("API v2.1: Auth & Tokens") == "api-v2-1-auth-tokens"
