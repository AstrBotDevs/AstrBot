from astrbot.core.utils.config_number import coerce_int_config


def test_overflowing_int_config_uses_default_before_applying_minimum() -> None:
    assert coerce_int_config(float("inf"), default=5, min_value=1) == 5
    assert coerce_int_config(float("-inf"), default=0, min_value=1) == 1
