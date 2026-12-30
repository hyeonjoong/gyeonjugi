from fields import split_line as f

assert f("a,b,c") == ["a", "b", "c"]
assert f('a,"b,c",d') == ["a", "b,c", "d"]
assert f('"say ""hi""",x') == ['say "hi"', "x"]
assert f("a,,") == ["a", "", ""]
assert f('"",b') == ["", "b"]
