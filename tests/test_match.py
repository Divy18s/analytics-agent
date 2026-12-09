from bench.match import lenient_match, strict_match


def test_strict_ignores_row_order_and_float_noise():
    assert strict_match([(1, "a"), (2, "b")], [(2, "b"), (1, "a")])
    assert strict_match([(0.30000000004,)], [(0.3,)])
    assert strict_match([(1.0,)], [(1,)])
    assert not strict_match([("a", 1)], [(1, "a")])          # column order matters for strict


def test_strict_is_set_based_like_bird():
    assert strict_match([(1,), (1,)], [(1,)])


def test_lenient_allows_extra_and_reordered_columns():
    gold = [("Chennai",), ("Delhi",)]
    pred = [("Chennai", 843), ("Delhi", 759)]
    assert not strict_match(pred, gold)
    assert lenient_match(pred, gold)
    assert lenient_match([(5, "x")], [("x", 5)])


def test_lenient_rejects_wrong_values_and_wrong_rows():
    assert not lenient_match([("Chennai", 843)], [("Delhi",)])
    assert not lenient_match([("a", 1), ("b", 2)], [("a",)])          # extra rows are wrong
    assert not lenient_match([("a", 2), ("b", 1)], [("a", 1), ("b", 2)])  # row pairing must match


def test_empty_results():
    assert strict_match([], []) and lenient_match([], [])
    assert not lenient_match([], [(1,)])
