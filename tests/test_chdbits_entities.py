"""CHDBits 签到误报「结果无法判断」的桩测试（不联网、不读真实凭据）。

用户实测 12-11：站点已显示「连续 15 天签到」，程序却报「签到结果无法判断」。
页面大量使用 &nbsp; 做字间距，而 chdbits._plain() 原先只去标签、不解码实体，
导致「签过&nbsp;到」这类提示无法命中 DONE_HINTS。

运行：
    python -B -m unittest discover -s tests -q
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from checkin.sites.chdbits import CHDBits, DONE_HINTS_DECODED  # noqa: E402

# 假 cookie：字段名与 NexusPHP 一致，值一律 FAKE，绝不接触真实凭据。
_FAKE_COOKIE = "c_secure_uid=FAKE; c_secure_pass=FAKE"

# GET 出的随机题表单：必须带 questionid 和一个 >0 的 choice[]，否则 run() 会提前拒绝。
_FORM = """<html><body><form method="post" action="bakatest.php">
<input type="hidden" name="questionid" value="320">
<input type="radio" name="choice[]" value="4">A
<input type="radio" name="choice[]" value="5">B
<input type="submit" name="submit" value="提交">
</form></body></html>"""

# 站点提示：三种写法都表达「今天已经签过到了(已连续15天签到)」。
_DONE_NBSP = "<html><body><div>今天&nbsp;已经&nbsp;签过&nbsp;到了(已&nbsp;连续&nbsp;15&nbsp;天&nbsp;签到)</div></body></html>"
_DONE_NUMERIC = "<html><body><div>今天&#160;已经&#160;签过&#160;到了(已&#160;连续&#160;15&#160;天&#160;签到)</div></body></html>"
_DONE_PLAIN = "<html><body><div>今天已经签过到了(已连续15天签到)</div></body></html>"

# GET 无表单但已签到的提示页（run() 的 GET 分支也要能识别）。
_DONE_GET_NBSP = "<html><body><div>今天&nbsp;已经&nbsp;签过&nbsp;到了</div></body></html>"

# 答题页规则说明区：带新表单 + 软文案，绝不能被当成签到成功。
_RULES_WITH_NEW_FORM = """<html><body><form>
<input type="hidden" name="questionid" value="321">
<input type="radio" name="choice[]" value="4">A
<div>答对可&nbsp;连续签到&nbsp;翻倍，获得&nbsp;5&nbsp;魔力值</div>
</form></body></html>"""

# 安全反例 1：POST 无表单规则页，只有 &nbsp; 分隔的软文案，无 DONE_HINT / 显式成功。
_RULES_NO_FORM_NBSP = """<html><body>
<div>答对可&nbsp;连续&nbsp;签到可翻倍，获得&nbsp;5&nbsp;魔力值</div>
</body></html>"""

# 安全反例 2：GET 无表单规则页含「请勿重复签到」这类规则措辞，不是排他播报。
_RULES_GET_REPEAT_NBSP = "<html><body><div>签到后请勿&nbsp;重复&nbsp;签到</div></body></html>"

# 排他播报即使伴随新表单也应判成功（EXPLICIT_OK_HINTS 不受 new_form 约束）。
_EXPLICIT_WITH_NEW_FORM = """<html><body><form>
<input type="hidden" name="questionid" value="322">
<input type="radio" name="choice[]" value="4">A
<div>恭喜，&nbsp;签到成功！</div>
</form></body></html>"""


class StubResponse:
    """最小响应桩：_text() / _guard() / url 检查需要的全部属性。"""

    def __init__(self, text: str, status_code: int = 200, url: str = ""):
        self.status_code = status_code
        self.text = text
        self.content = None  # 让 _text() 走 text 分支
        self.url = url
        self.headers: dict = {}


class StubSession:
    """记录调用但不发任何网络请求的会话桩。"""

    def __init__(self, get_html: str, post_html: str):
        self.get_html = get_html
        self.post_html = post_html
        self.calls: list[tuple[str, str]] = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url))
        return StubResponse(self.get_html, url=url)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url))
        return StubResponse(self.post_html, url=url)


def make_site(get_html: str, post_html: str) -> tuple[CHDBits, StubSession]:
    site = CHDBits({"cookie": _FAKE_COOKIE})
    session = StubSession(get_html, post_html)
    site.session = lambda headers=None, cookie=None, browser=None: session
    return site, session


def render(lines) -> str:
    return "\n".join(line.render() for line in lines)


class TestPlainEntityDecoding(unittest.TestCase):
    """_plain() 保持严格；只有 _plain_decoded() 解码实体、合并汉字间视觉间距。"""

    def test_nbsp_entity_is_decoded_and_cjk_spacing_collapsed(self) -> None:
        # 安全隔离的根：严格文本不解码，规则区软文案不会被拼成连续词组。
        strict = CHDBits._plain(_DONE_NBSP)
        self.assertIn("&nbsp;", strict)
        self.assertNotIn("签过到", strict)

        plain = CHDBits._plain_decoded(_DONE_NBSP)
        self.assertNotIn("&nbsp;", plain)
        self.assertIn("签过到", plain)
        self.assertTrue(any(hint in plain for hint in DONE_HINTS_DECODED))

    def test_numeric_entity_is_decoded_and_cjk_spacing_collapsed(self) -> None:
        plain = CHDBits._plain_decoded(_DONE_NUMERIC)
        self.assertNotIn("&#160;", plain)
        self.assertIn("签过到", plain)
        self.assertTrue(any(hint in plain for hint in DONE_HINTS_DECODED))

    def test_plain_text_without_entities_unchanged(self) -> None:
        """对照组：原本就连续的文案，行为不得改变。"""
        plain = CHDBits._plain_decoded(_DONE_PLAIN)
        self.assertIn("签过到", plain)
        self.assertIn("连续15天签到", plain)
        self.assertTrue(any(hint in plain for hint in DONE_HINTS_DECODED))

    def test_amp_entity_decoded(self) -> None:
        plain = CHDBits._plain_decoded("<div>A&amp;B&nbsp;C</div>")
        self.assertIn("A&B", plain)
        self.assertNotIn("&amp;", plain)

    def test_digits_and_cjk_spacing_kept_separate(self) -> None:
        """只合并汉字之间的空白，数字与汉字之间保留空格，CONSEC 仍能取到天数。"""
        plain = CHDBits._plain_decoded(_DONE_NBSP)
        self.assertIn("连续 15 天", plain)


class TestRunDoneDetection(unittest.TestCase):
    """完整 run() 流程：实体分隔的「已签到」必须判为已签到，而不是「无法判断」。"""

    def test_nbsp_separated_done_returns_today_signed(self) -> None:
        site, _ = make_site(_FORM, _DONE_NBSP)
        lines = site.run()
        self.assertIn("今日已签到", render(lines))

    def test_numeric_entity_separated_done_returns_today_signed(self) -> None:
        site, _ = make_site(_FORM, _DONE_NUMERIC)
        lines = site.run()
        self.assertIn("今日已签到", render(lines))

    def test_plain_done_still_returns_today_signed(self) -> None:
        site, _ = make_site(_FORM, _DONE_PLAIN)
        lines = site.run()
        self.assertIn("今日已签到", render(lines))

    def test_get_page_without_form_recognises_nbsp_done(self) -> None:
        """GET 拿到无表单提示页时也要识别实体分隔的已签到。"""
        site, _ = make_site(_DONE_GET_NBSP, "")
        lines = site.run()
        self.assertIn("今日已签到", render(lines))

    def test_rules_page_with_new_form_not_mistaken_for_done(self) -> None:
        """规则说明页含「连续签到/获得魔力」但带新表单，不得判成功或已签到。"""
        site, _ = make_site(_FORM, _RULES_WITH_NEW_FORM)
        with self.assertRaises(RuntimeError) as ctx:
            site.run()
        self.assertIn("签到没生效", str(ctx.exception))
        self.assertNotIn("今日已签到", str(ctx.exception))

    def test_nbsp_rules_page_without_form_never_claims_success(self) -> None:
        """安全回归：无表单规则页的 &nbsp; 软文案不得谎报成功、导致真实漏签。"""
        site, _ = make_site(_FORM, _RULES_NO_FORM_NBSP)
        with self.assertRaises(RuntimeError) as ctx:
            site.run()
        msg = str(ctx.exception)
        self.assertTrue("签到结果无法判断" in msg or "没生效" in msg, msg)
        self.assertNotIn("签到成功", msg)
        self.assertNotIn("本次魔力", msg)

    def test_nbsp_rules_page_get_does_not_claim_already_signed(self) -> None:
        """安全回归：GET 规则页含「请勿重复签到」，不得误报今日已签到。"""
        site, _ = make_site(_RULES_GET_REPEAT_NBSP, "")
        with self.assertRaises(RuntimeError) as ctx:
            site.run()
        msg = str(ctx.exception)
        self.assertIn("找不到 questionid", msg)
        self.assertNotIn("今日已签到", msg)

    def test_explicit_ok_with_new_form_still_succeeds(self) -> None:
        """排他播报不受 new_form 约束，这条既有行为不能被修复破坏。"""
        site, _ = make_site(_FORM, _EXPLICIT_WITH_NEW_FORM)
        lines = site.run()
        self.assertIn("签到成功", render(lines))


if __name__ == "__main__":
    unittest.main()
