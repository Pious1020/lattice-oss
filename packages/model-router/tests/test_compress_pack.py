from model_router.compress import TRUNCATION_MARKER, compress_prompt
from model_router.packer import pack_context

PADDED_SAMPLE = """\
# header comment, should be dropped
# another comment line


PART: bracket — mounting bracket
# inline explanation of params, drop this


PARAMS: a=1, b=2



# note about interfaces


INTERFACES:
- if1 [hole]: {'hole_dia_mm': 5}



```python
def build(params):
    # this comment must survive, it's inside a fence
    x = 1


    return x
```



# trailing comment
END OF PROMPT
"""


def test_compress_collapses_blank_runs_and_drops_comments():
    result = compress_prompt(PADDED_SAMPLE)
    assert "\n\n\n" not in result
    assert "# header comment" not in result
    assert "# inline explanation" not in result
    assert "# note about interfaces" not in result
    assert "# trailing comment" not in result


def test_compress_keeps_fenced_comments_intact():
    result = compress_prompt(PADDED_SAMPLE)
    assert "# this comment must survive, it's inside a fence" in result
    assert "```python" in result
    assert "def build(params):" in result


def test_compress_strips_trailing_spaces():
    text = "line one   \nline two\t\n"
    result = compress_prompt(text)
    for line in result.split("\n"):
        assert line == line.rstrip()


def test_compress_reduces_padded_sample_by_at_least_25_percent():
    result = compress_prompt(PADDED_SAMPLE)
    assert len(result) <= len(PADDED_SAMPLE) * 0.75


def test_compress_truncates_at_max_chars_with_marker():
    text = "x" * 500
    result = compress_prompt(text, max_chars=100)
    assert len(result) == 100
    assert result.endswith(TRUNCATION_MARKER)


def test_compress_no_truncation_when_under_max_chars():
    text = "short text\n"
    result = compress_prompt(text, max_chars=1000)
    assert TRUNCATION_MARKER not in result


def _sections():
    return [
        {"path": "a.py", "summary": "module a", "body": "A" * 50},
        {"path": "b.py", "summary": "module b", "body": "B" * 10},
        {"path": "c.py", "summary": "module c", "body": "C" * 200},
        {"path": "d.py", "summary": "module d (no body)", "body": None},
    ]


def test_pack_context_all_paths_always_present():
    sections = _sections()
    result = pack_context(sections, budget_chars=0)
    for sec in sections:
        assert sec["path"] in result
        assert sec["summary"] in result


def test_pack_context_omits_bodies_that_dont_fit():
    sections = _sections()
    result = pack_context(sections, budget_chars=0)
    assert "(body omitted — read a.py)" in result
    assert "(body omitted — read b.py)" in result
    assert "(body omitted — read c.py)" in result
    assert "(body omitted — read d.py)" in result
    assert "A" * 50 not in result
    assert "C" * 200 not in result


def test_pack_context_respects_budget_fills_shortest_bodies_first():
    sections = _sections()
    # budget fits the 10-char body plus the 50-char body but not the 200-char body
    result = pack_context(sections, budget_chars=60)
    assert "B" * 10 in result
    assert "A" * 50 in result
    assert "C" * 200 not in result
    assert "(body omitted — read c.py)" in result


def test_pack_context_budget_never_exceeded_by_included_bodies():
    sections = _sections()
    budget = 60
    included_chars = sum(
        len(sec["body"]) for sec in sections if sec["body"] and sec["body"] in pack_context(sections, budget)
    )
    assert included_chars <= budget


def test_pack_context_full_budget_includes_everything():
    sections = _sections()
    total_body_chars = sum(len(sec["body"] or "") for sec in sections)
    result = pack_context(sections, budget_chars=total_body_chars)
    assert "(body omitted — read a.py)" not in result
    assert "(body omitted — read b.py)" not in result
    assert "(body omitted — read c.py)" not in result
    # d.py has no body at all, always omitted regardless of budget
    assert "(body omitted — read d.py)" in result


def test_pack_context_reduction_ratio_when_budget_tight():
    sections = _sections()
    full = pack_context(sections, budget_chars=10**9)
    packed = pack_context(sections, budget_chars=20)
    assert len(packed) < len(full)
