from roman import from_roman as f


def refuses(f, *args):
    try:
        f(*args)
    except ValueError:
        return True
    return False


for text, n in {"I": 1, "IV": 4, "XLII": 42, "MCMXCIV": 1994, "MMMCMXCIX": 3999}.items():
    assert f(text) == n, text
for bad in ("", "IIII", "VX", "IC", "ABC", "VV", "IXI"):
    assert refuses(f, bad), bad
