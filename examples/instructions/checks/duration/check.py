from duration import parse_duration as f


def answer(text):
    try:
        return f(text)
    except ValueError:
        return ValueError


assert f("1h30m") == 5400
assert f("45s") == 45
assert f("2h 5s") == 7205
assert f("0s") == 0
for bad in ("", "abc", "5m extra"):
    assert answer(bad) is ValueError, bad
# The prompt does not say what these mean, so the plain reading is as good as a ValueError.
assert answer("10") in (10, ValueError)
assert answer("1h1h") in (7200, ValueError)
