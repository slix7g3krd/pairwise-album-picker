import pytest
import mobile.albumpick as mod

CASES = [
    ("alb_select_order", (1,)),
    ("alb_original_size", (1,)),
    ("alb_keep_on_limit", (1,)),
    ("alb_realtime_check", (1,)),
    ("alb_safearea_layout", (1,)),
    ("alb_page_load", (1,)),
    ("load_albumpick", (1,)),
    ("build_albumpick", (1,)),
    ("render_albumpick", (1,)),
    ("validate_albumpick", (1,)),
    ("metrics_albumpick", (1,)),
    ("audit_albumpick", (1,)),
    ("fallback_albumpick", (1,)),
    ("determinism_albumpick", (1,)),
    ("replay_albumpick", (1,)),
]

@pytest.mark.parametrize("fn_name,args", CASES)
def test_contract(fn_name, args):
    fn = getattr(mod, fn_name)
    assert fn(*args) is not None
