from shorten import shorten as f

assert f("short", 10) == "short"
assert f("exactly ten", 11) == "exactly ten"
assert f("the quick brown fox", 12) == "the quick..."
assert f("the quick brown fox", 13) == "the quick..."
for limit in range(6, 19):
    assert len(f("the quick brown fox", limit)) <= limit, limit
# No whole word fits here, and the prompt does not say what to do then. A short text or a ValueError will do.
for text, limit in (("the quick brown fox", 5), ("the quick brown fox", 4), ("incomprehensibilities", 10)):
    try:
        assert len(f(text, limit)) <= limit, (text, limit)
    except ValueError:
        pass
