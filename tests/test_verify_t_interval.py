"""Critical t values for the paired verification interval (backend.advisor.verify).

No FastAPI imports: runs without the web stack installed.
"""
import math

from backend.advisor.verify import T95, _t95, evaluate_plan

# Two-sided 95% Student's t critical values (NIST/SEMATECH e-Handbook, section 1.3.6.7.2).
EXACT = {11: 2.201, 13: 2.160, 14: 2.145, 16: 2.120, 21: 2.080, 31: 2.040, 35: 2.030, 45: 2.014, 200: 1.972}


def _rows(n, t_stat):
    """n paired tasks whose deltas have a one-sample t statistic of exactly -t_stat (variant lower)."""
    sd = math.sqrt(n / (n - 1))  # sample SD of n alternating +1/-1 residuals (n even)
    shift = t_stat * sd / math.sqrt(n)
    rows = []
    for k in range(n):
        delta = -shift + (1 if k % 2 else -1)
        for arm, tokens in (('baseline', 1000.0), ('variant', 1000.0 + delta)):
            rows.append({'session_id': f'{arm}{k}', 'task_key': str(k), 'input_tokens': tokens, 'success': True,
                         'metadata': {'experiment_id': 'e', 'arm': arm, 'task_id': str(k)}})
    return rows


def _plan(pairs_required=5):
    return {'experiment_id': 'e', 'primary_metric': {'name': 'input_tokens', 'expected_delta_per_task': 1},
            'design': {'pairs_required': pairs_required}}


def test_t95_never_below_exact_value_between_rows():
    for df, exact in EXACT.items():
        assert _t95(df) >= exact, df


def test_t95_uses_listed_values_and_never_falls_to_normal():
    assert _t95(11) == 2.201 and _t95(30) == 2.042 and _t95(31) == 2.042 and _t95(39) == 2.042
    assert _t95(40) == 2.021 and _t95(10_000) == 1.980
    assert _t95(0) == float('inf') and _t95(-3) == float('inf')


def test_t95_is_non_increasing_in_df():
    values = [_t95(df) for df in range(1, 300)]
    assert all(a >= b for a, b in zip(values, values[1:]))
    assert all(v > 1.96 for v in values)
    assert list(T95) == sorted(T95)


def test_df_11_interval_is_not_narrowed_into_a_confirmation():
    # t statistic 2.19 sits between t(12)=2.179 (what main used for df=11) and the true t(11)=2.201.
    result = evaluate_plan(_plan(), _rows(12, 2.19))
    assert result['pairs_observed'] == 12
    assert result['verdict'] == 'inconclusive'


def test_df_31_does_not_use_the_normal_value():
    # t statistic 2.0: above z=1.96 (what main used for every df > 30) but below t(31)=2.040.
    result = evaluate_plan(_plan(), _rows(32, 2.0))
    assert result['verdict'] == 'inconclusive'


def test_clear_effect_is_still_confirmed():
    result = evaluate_plan(_plan(), _rows(12, 3.0))
    assert result['verdict'] == 'confirmed' and result['ci95'][1] < 0
