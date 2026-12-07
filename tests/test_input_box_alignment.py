#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""中文输入框「拼音候选 + 原文高亮」接入链路的回归测试。

业务场景
--------
中文输入框（输入法风格的编辑器）需要把 pypinyin 的转换结果和用户输入的
原文片段一起渲染：

* 汉字：以「原文字符区间」为高亮锚点，``pinyin(..., heteronym=True)`` 返回
  的多音字候选列表整体挂在该锚点上，供候选面板选择；
* 英文片段、数字、符号：不属于汉字词典，交给 pypinyin 现有的
  ``errors`` 策略处理（``'default'`` 保留原片段 / ``'ignore'`` 丢弃 /
  ``'replace'`` 替换为 unicode 编码 / ``'exception'`` 抛出），或者交给
  业务方提供的可调用对象（``errors=callback``）处理，回调的返回值按
  pypinyin 的公开归一化规则进入展示数据。

本文件只交付测试代码。为了把「接入链路」固定下来，文件内包含一个最小的
参考装配层：

* :func:`align_by_output_index`：被回归的反模式 —— 直接把 ``pinyin()``
  返回列表的下标当作原文字符下标（``zip(text, groups)``）；
* :func:`build_editor_spans`：推荐的正确装配 —— 复用与 ``pinyin()`` 字符串
  入口相同的分词（:func:`pypinyin.core.seg`，上游测试也在使用），还原每个
  分词段的字符偏移，逐段取得结果并按「汉字每字一组 / 非汉字段按策略与回调
  粒度」锚定到原文区间；粒度无法无歧义确定时显式抛
  :class:`AlignmentLostError`，而不是猜测下标。

回归要点
~~~~~~~~
1. ``pinyin()`` 的返回是**按分词段/转换组扁平排列**的，不携带任何原文偏移。
   「第 i 个结果组对应原文第 i 个字符」只在纯汉字（每个汉字恰好一个外层组）
   时碰巧成立。出现连续非汉字段（``default`` 把整段保留为一个组）、
   ``ignore`` 丢弃非汉字、或业务回调改变返回粒度时，下标方案会静默错位或被
   ``zip`` 截断 —— 此时 ``pinyin()`` 仍然正常返回、没有异常，正常返回不能
   掩盖定位信息已经丢失。
2. 业务回调的返回结果及其粒度必须被完整保护：返回字符串是「整段一个展示
   组」；返回扁平列表是「逐项多个组」；返回嵌套列表（每组多个候选）时，
   外层组对应一个原文锚点、内层才是候选，不能被拍平。
3. 多音字候选必须按「一个汉字一个外层候选组」的粒度参与展示；词语库给出
   语境读音、单字库给出全部多音字读音，都是需要保护的公开语义。
4. 不把「当前实现返回的组数恰好等于字符数」当作「每个字符各有一项」的
   保证：混合文本下组数与字符数本来就可能不同；即使总数巧合相等，组边界
   也可能与字符边界完全不同（见
   ``TestOutputIndexAlignmentFailure.test_equal_group_count_is_not_per_char_guarantee``）。
"""

from __future__ import unicode_literals

from collections import namedtuple

import pytest

from pypinyin import Style, lazy_pinyin, pinyin
from pypinyin.constants import RE_HANS
from pypinyin.core import seg
from pypinyin.exceptions import PinyinNotFoundException


# ---------------------------------------------------------------------------
# 测试固定语料与公开结果（均对照当前仓库的公开 API 实际输出逐字锁定）
# ---------------------------------------------------------------------------

#: 7 个码位：你 好 a b ， 世 界；其中 ``ab，`` 是连续的英文+全角逗号非汉字段。
MIXED_TEXT = '你好ab，世界'

#: MIXED_TEXT 在 errors='default' + heteronym=True 下的完整公开结果。
MIXED_DEFAULT_GROUPS = [
    ['nǐ'], ['hǎo'], ['ab，'], ['shì'], ['jiè'],
]

#: 两个非汉字段采用不同回调粒度、但总组数恰好等于字符数的语料。
COMPOUND_TEXT = '你ab好cd吗'

#: 多音字「长」「乐」被非汉字段隔开、且其后还跟着逗号的候选错位语料。
CANDIDATE_TEXT = '你好ab长，乐'


# ---------------------------------------------------------------------------
# 接入链路的最小参考实现（测试内 harness，不修改 pypinyin 源码）
# ---------------------------------------------------------------------------

#: 一个原文高亮区间及其拼音候选。
#:
#: :param start: 区间在原始输入字符串中的半开起始码位偏移
#: :param end: 半开结束偏移（``text == original[start:end]``）
#: :param text: 区间对应的原文片段
#: :param candidates: 该区间参与候选展示的读音列表（保留 pypinyin 返回顺序）
#: :param kind: ``'han'`` 单汉字锚点；``'non_han'`` 英文/符号段锚点；
#:              ``'index'`` 仅用于朴素下标方案的对照输出
EditorSpan = namedtuple(
    'EditorSpan', ('start', 'end', 'text', 'candidates', 'kind'))


class AlignmentLostError(AssertionError):
    """pypinyin 正常返回了结果，但输出组无法按公开粒度无损锚定回原文区间。

    输入框接入层应当把这种情况当作定位失败显式处理（例如回退到不高亮或
    要求回调提供区间契约），而不是继续用输出下标猜测原文位置。
    """


def iter_segments_with_offsets(text):
    """返回 ``[(start, end, segment), ...]``，分词口径与字符串入口一致。

    ``pypinyin.pinyin(text)`` 对字符串先调用 :func:`pypinyin.core.seg`
    分词；该函数先按是否汉字切出连续段，再用最大匹配对汉字段二次分词，
    其输出是对原文的精确划分（各段拼接等于原文），因此可用游标还原偏移。
    """
    segments = seg(text)
    result = []
    offset = 0
    for piece in segments:
        start = offset
        end = offset + len(piece)
        result.append((start, end, piece))
        offset = end
    if offset != len(text):
        raise AlignmentLostError(
            'segmentation does not partition the original text: '
            'text=%r segments=%r' % (text, segments))
    return result


def align_by_output_index(text, groups):
    """朴素下标对齐方案（被回归揭示的反模式）。

    模拟输入框里常见的写法：

    .. code-block:: python

        for i, ch in enumerate(text):
            bind_highlight(ch, groups[i])
        # 或：for ch, group in zip(text, groups): ...

    它假设「第 i 个输出组 == 原文第 i 个字符」，不使用任何偏移信息，
    也不校验组粒度。``zip`` 还会在组数少于字符数时静默截断。
    """
    return [
        EditorSpan(start=i, end=i + 1, text=ch,
                   candidates=tuple(group), kind='index')
        for i, (ch, group) in enumerate(zip(text, groups))
    ]


def _anchor_non_han_run(piece, start, groups):
    """把一个非汉字分词段的输出组锚定到该段的原文区间。

    粒度规则完全来自 pypinyin 对 ``errors`` 策略/回调返回值的公开归一化：

    * 空结果（``'ignore'``、回调返回 ``None``/``[]``）：不产生候选锚点；
    * 恰好一个外层组（``'default'``/``'replace'`` 整段字符串、回调返回
      字符串或单个嵌套候选组）：整段一个高亮区间；
    * 组数恰好等于段内码位数（回调返回逐字符扁平列表或逐字符嵌套候选）：
      逐码位建立锚点；
    * 其他情况：公开结果不携带偏移，无法无歧义定位，抛
      :class:`AlignmentLostError`。
    """
    if not groups:
        return []

    if len(groups) == 1:
        return [
            EditorSpan(start=start, end=start + len(piece), text=piece,
                       candidates=tuple(groups[0]), kind='non_han')
        ]

    if len(groups) == len(piece):
        return [
            EditorSpan(start=start + i, end=start + i + 1, text=ch,
                       candidates=tuple(group), kind='non_han')
            for i, (ch, group) in enumerate(zip(piece, groups))
        ]

    raise AlignmentLostError(
        'non-Han run %r (%d chars) produced %d output groups; '
        'there is no public offset metadata to anchor the groups, '
        'so the integration must use a span-aware callback contract '
        'instead of output indices' % (piece, len(piece), len(groups)))


def build_editor_spans(text, errors='default', heteronym=True,
                       style=Style.TONE, callback=None):
    """参考的正确接入链路：产出带原文偏移的展示锚点列表。

    逐分词段调用公开的 :func:`pypinyin.pinyin`（每段的结果组与该段区间
    一一对应、粒度已知），再把候选组装配成 :class:`EditorSpan`。
    「逐段调用的结果拼起来 == 对整串调用一次的结果」由
    :meth:`TestSpanAwareChainContract.test_span_assembly_groups_match_single_whole_text_call`
    锁定，因此该参考链路与直接对输入框整串调用并不矛盾。

    :param callback: 业务回调；传入时等价于 ``errors=callback``，
                      用于显式表达「英文片段和符号交给业务回调」。
    """
    policy = callback if callback is not None else errors
    spans = []

    for start, end, piece in iter_segments_with_offsets(text):
        groups = pinyin(
            piece, style=style, heteronym=heteronym, errors=policy)

        if RE_HANS.match(piece):
            # 汉字段的公开粒度：词语库条目与单字库路径都按「每个汉字一个
            # 外层候选组」返回（组内才是多音字候选列表）。
            if len(groups) != len(piece):
                raise AlignmentLostError(
                    'Han segment %r has %d chars but produced %d groups'
                    % (piece, len(piece), len(groups)))
            for i, group in enumerate(groups):
                spans.append(
                    EditorSpan(start=start + i, end=start + i + 1,
                               text=piece[i], candidates=tuple(group),
                               kind='han'))
            continue

        spans.extend(_anchor_non_han_run(piece, start, groups))

    return spans


def flatten_span_candidates(spans):
    """把展示锚点还原成 pypinyin 风格的外层组列表，便于与整串调用对比。"""
    return [list(span.candidates) for span in spans]


def assert_spans_anchored(spans, text):
    """定位完整性审计：每个锚点的区间必须真实对得上原文，且有序不重叠。"""
    cursor = 0
    for span in spans:
        assert 0 <= span.start < span.end <= len(text)
        assert text[span.start:span.end] == span.text
        assert span.start >= cursor
        cursor = span.end


# ---------------------------------------------------------------------------
# 1. 揭示「依靠输出下标定位原文」何时失效
# ---------------------------------------------------------------------------

class TestOutputIndexAlignmentFailure(object):
    """下标方案的失效边界：输出组粒度 != 每字符一组时静默错位/截断。"""

    def test_index_scheme_happens_to_work_for_pure_han_text(self):
        # 纯汉字输入下，当前实现恰好每个汉字返回一个外层组，下标方案成立。
        text = '中心长'
        groups = pinyin(text, heteronym=True)
        assert groups == [
            ['zhōng', 'zhòng'], ['xīn'], ['zhǎng', 'cháng'],
        ]

        anchors = align_by_output_index(text, groups)
        assert [anchor.text for anchor in anchors] == list(text)
        # 多音字候选整体挂在对应汉字上，没有被拆成多个锚点。
        assert anchors[2].candidates == ('zhǎng', 'cháng')
        # 注意：这里 ``len(groups) == len(text)`` 是纯汉字语义下的结构事实，
        # 不能推广到含英文/符号的混合输入（见下面的用例）。
        assert len(groups) == len(text)

    def test_multi_char_non_han_run_default_policy_silently_misaligns(self):
        text = MIXED_TEXT
        # 链路正常返回、不抛任何异常：default 策略把连续非汉字段整段保留。
        groups = pinyin(text, heteronym=True, errors='default')
        assert groups == MIXED_DEFAULT_GROUPS
        assert len(groups) == 5
        assert len(text) == 7  # 组数与字符数已经不一致

        anchors = align_by_output_index(text, groups)

        # zip 静默截断：只有前 5 个字符拿到锚点，「世」「界」完全没有高亮。
        assert [anchor.text for anchor in anchors] == ['你', '好', 'a', 'b', '，']
        assert len(anchors) == len(groups) < len(text)

        # 具体错位证据：属于「世」的 shì 被贴到字母 b；
        # 属于「界」的 jiè 被贴到全角逗号；英文段整组候选被贴到字母 a。
        anchored = {anchor.text: anchor for anchor in anchors}
        assert anchored['a'].candidates == ('ab，',)
        assert anchored['b'].candidates == ('shì',)
        assert anchored['，'].candidates == ('jiè',)
        assert '世' not in [anchor.text for anchor in anchors]
        assert '界' not in [anchor.text for anchor in anchors]

        # 同一条链路改用区间感知装配后，候选回到真实原文区间。
        spans = build_editor_spans(text)
        assert [(s.start, s.end, s.text) for s in spans] == [
            (0, 1, '你'), (1, 2, '好'), (2, 5, 'ab，'),
            (5, 6, '世'), (6, 7, '界'),
        ]
        assert spans[2].kind == 'non_han'
        assert spans[2].candidates == ('ab，',)
        assert spans[3].candidates == ('shì',)
        assert spans[4].candidates == ('jiè',)
        assert_spans_anchored(spans, text)

    def test_ignore_policy_drops_non_han_run_and_shifts_everything_after(self):
        text = MIXED_TEXT
        groups = pinyin(text, heteronym=True, errors='ignore')
        assert groups == [['nǐ'], ['hǎo'], ['shì'], ['jiè']]

        anchors = align_by_output_index(text, groups)
        # 非汉字段被整段丢弃后，后续所有输出组相对原文字符发生前移错位：
        # 原文下标 2 的 'a' 拿到的是「世」的 shì，下标 3 的 'b' 拿到「界」的 jiè。
        assert anchors[2].text == 'a'
        assert anchors[2].candidates == ('shì',)
        assert anchors[3].text == 'b'
        assert anchors[3].candidates == ('jiè',)

        # 正确链路：ignore 不产生候选锚点，但保留真实偏移，汉字不被错位。
        spans = build_editor_spans(text, errors='ignore')
        assert [(s.start, s.end, s.text, s.candidates) for s in spans] == [
            (0, 1, '你', ('nǐ',)),
            (1, 2, '好', ('hǎo',)),
            (5, 6, '世', ('shì',)),
            (6, 7, '界', ('jiè',)),
        ]
        assert_spans_anchored(spans, text)

    def test_equal_group_count_is_not_per_char_guarantee(self):
        """总数相等也不能证明逐字对齐：回调粒度可以制造「等量但错位」。"""

        def business_callback(chars):
            # 业务回调对不同英文段使用不同展示粒度：
            # 'ab' 整段返回一个业务 token；'cd' 拆成 3 个展示项。
            if chars == 'ab':
                return ['AB']
            if chars == 'cd':
                return ['c', 'd', '#']
            return list(chars)

        text = COMPOUND_TEXT
        groups = pinyin(text, heteronym=True, errors=business_callback)

        # pypinyin 忠实保留回调粒度与多音字候选，调用正常。
        assert groups == [
            ['nǐ'], ['AB'], ['hǎo', 'hào'], ['c'], ['d'], ['#'],
            ['ma', 'má', 'mǎ'],
        ]
        # 关键反例：输出组数 7 == 原文字符数 7，但组边界与字符边界完全不同。
        assert len(groups) == len(text) == 7

        paired = [(anchor.text, anchor.candidates)
                  for anchor in align_by_output_index(text, groups)]
        # 下标方案的实际配对：从第一个非汉字段起全部错位；
        # 首尾两组因总数巧合看起来正常，更具迷惑性。
        assert paired[0] == ('你', ('nǐ',))
        assert paired[1] == ('a', ('AB',))
        assert paired[2] == ('b', ('hǎo', 'hào'))
        assert paired[3] == ('好', ('c',))
        assert paired[4] == ('c', ('d',))
        assert paired[5] == ('d', ('#',))
        assert paired[6] == ('吗', ('ma', 'má', 'mǎ'))
        # 业务 token '#' 不对应任何原文码位，却被下标方案贴到了 'd' 上。

        # 区间感知装配器能锚定「整段一组」的 'ab'；对 'cd' 这种
        # 2 字符 -> 3 组的回调粒度，公开 API 没有偏移信息，必须显式失败。
        with pytest.raises(AlignmentLostError):
            build_editor_spans(text, callback=business_callback)

    def test_lazy_pinyin_flat_strings_have_the_same_alignment_hazard(self):
        text = MIXED_TEXT
        readings = lazy_pinyin(text, errors='default')
        assert readings == ['ni', 'hao', 'ab，', 'shi', 'jie']

        # lazy_pinyin 把每个外层组压成一个字符串，但组粒度与 pinyin() 相同，
        # 下标对齐的失效模式不变。
        anchors = align_by_output_index(text, [[reading] for reading in readings])
        assert anchors[2].text == 'a'
        assert anchors[2].candidates == ('ab，',)
        assert anchors[3].text == 'b'
        assert anchors[3].candidates == ('shi',)
        assert len(anchors) == 5 < len(text)

    def test_pure_english_run_collapses_to_one_group_regardless_of_length(self):
        text = 'Hello, world!'  # 13 个码位的纯英文+符号段
        groups = pinyin(text, errors='default')
        assert groups == [['Hello, world!']]

        anchors = align_by_output_index(text, groups)
        assert len(anchors) == 1
        # 唯一的组被贴到首字符 'H' 上，剩余 12 个字符全部丢失高亮。
        assert anchors[0].text == 'H'
        assert anchors[0].candidates == ('Hello, world!',)

        spans = build_editor_spans(text)
        assert spans == [
            EditorSpan(0, 13, 'Hello, world!', ('Hello, world!',), 'non_han'),
        ]
        assert_spans_anchored(spans, text)


# ---------------------------------------------------------------------------
# 2. 保护业务回调结果及其参与展示时的粒度
# ---------------------------------------------------------------------------

class TestCallbackResultGranularity(object):

    def test_callback_receives_non_han_segments_and_result_is_verbatim(self):
        calls = []

        def business_callback(chars):
            calls.append(chars)
            return 'token:' + chars

        text = MIXED_TEXT
        groups = pinyin(text, heteronym=True, errors=business_callback)

        # 回调只收到分词后的连续非汉字段（这里只有 'ab，'），
        # 回调返回的字符串被原样包装为一个外层候选组。
        assert calls == ['ab，']
        assert groups == [
            ['nǐ'], ['hǎo'], ['token:ab，'], ['shì'], ['jiè'],
        ]

        spans = build_editor_spans(text, callback=business_callback)
        non_han_spans = [span for span in spans if span.kind == 'non_han']
        assert non_han_spans == [
            EditorSpan(2, 5, 'ab，', ('token:ab，',), 'non_han'),
        ]
        assert_spans_anchored(spans, text)

    def test_callback_flat_list_keeps_per_character_granularity(self):
        text = MIXED_TEXT
        groups = pinyin(text, heteronym=True, errors=list)
        assert groups == [
            ['nǐ'], ['hǎo'], ['a'], ['b'], ['，'], ['shì'], ['jiè'],
        ]

        spans = build_editor_spans(text, callback=list)
        non_han_spans = [span for span in spans if span.kind == 'non_han']
        assert [(s.start, s.end, s.text, s.candidates)
                for s in non_han_spans] == [
            (2, 3, 'a', ('a',)),
            (3, 4, 'b', ('b',)),
            (4, 5, '，', ('，',)),
        ]
        assert_spans_anchored(spans, text)

        # 此夹具下组数恰好等于字符数，但这是回调选择逐字符粒度的结果，
        # 不是 pypinyin 对「每个字符一项」的通用保证。
        assert len(groups) == len(text)

    def test_callback_nested_lists_are_candidate_groups_not_flat_items(self):
        def business_callback(chars):
            # 业务侧为每个字符提供多个展示候选（大小写/异体等）。
            return [[c, c.swapcase()] if c.isalpha() else [c]
                    for c in chars]

        text = MIXED_TEXT
        groups = pinyin(text, heteronym=True, errors=business_callback)
        assert groups == [
            ['nǐ'], ['hǎo'],
            ['a', 'A'], ['b', 'B'], ['，'],
            ['shì'], ['jiè'],
        ]

        spans = build_editor_spans(text, callback=business_callback)
        anchored = {(s.start, s.end): s for s in spans}
        # 每个外层组仍是一个原文锚点，内层候选完整保留、未被拍平成新锚点。
        assert anchored[(2, 3)].candidates == ('a', 'A')
        assert anchored[(3, 4)].candidates == ('b', 'B')
        assert anchored[(4, 5)].candidates == ('，',)
        assert len(spans) == len(text)
        assert_spans_anchored(spans, text)

    def test_callback_nested_candidates_respect_heteronym_switch(self):
        def business_callback(chars):
            return [[c, c.upper()] for c in chars]

        # heteronym=True：回调的嵌套候选按组完整保留。
        assert pinyin('ab', heteronym=True, errors=business_callback) == [
            ['a', 'A'], ['b', 'B'],
        ]
        # heteronym=False：每組只取第一个候选（公开归一化语义）。
        assert pinyin('ab', heteronym=False, errors=business_callback) == [
            ['a'], ['b'],
        ]

    @pytest.mark.parametrize('empty_result', [None, []])
    def test_callback_falsy_result_produces_no_groups(self, empty_result):
        text = MIXED_TEXT
        callback = lambda chars: empty_result  # noqa: E731

        groups = pinyin(text, heteronym=True, errors=callback)
        assert groups == [['nǐ'], ['hǎo'], ['shì'], ['jiè']]

        spans = build_editor_spans(text, callback=callback)
        assert [(span.start, span.text) for span in spans] == [
            (0, '你'), (1, '好'), (5, '世'), (6, '界'),
        ]
        assert_spans_anchored(spans, text)

    def test_builtin_replace_policy_is_one_group_per_non_han_run(self):
        text = MIXED_TEXT
        groups = pinyin(text, heteronym=True, errors='replace')
        # 多字符非汉字段的 replace 结果是各字符 unicode 编码拼接成的一个字符串。
        assert groups == [
            ['nǐ'], ['hǎo'], ['6162ff0c'], ['shì'], ['jiè'],
        ]

        spans = build_editor_spans(text, errors='replace')
        run = [span for span in spans if span.kind == 'non_han'][0]
        assert (run.start, run.end, run.text, run.candidates) == (
            2, 5, 'ab，', ('6162ff0c',))
        assert_spans_anchored(spans, text)

    def test_exception_policy_still_propagates_to_chain(self):
        # 现有错误策略中的 'exception' 不在接入层被吞掉，交由业务异常处理。
        with pytest.raises(PinyinNotFoundException):
            pinyin('你好a', errors='exception')
        with pytest.raises(PinyinNotFoundException):
            build_editor_spans('你好a', errors='exception')


# ---------------------------------------------------------------------------
# 3. 保护多音字候选参与展示时的结果粒度与公开读音语义
# ---------------------------------------------------------------------------

class TestHeteronymDisplayGranularity(object):

    def test_lone_polyphonic_char_exposes_all_readings_in_one_group(self):
        # 单字库的公开多音字语义：一个汉字一个外层组，组内列出全部读音，
        # 顺序以内置字典为准；heteronym=False 时只保留首选读音。
        assert pinyin('长', heteronym=True) == [['zhǎng', 'cháng']]
        assert pinyin('乐', heteronym=True) == [['lè', 'yuè']]
        assert pinyin('行', heteronym=True) == [
            ['xíng', 'háng', 'héng', 'xìng', 'hàng'],
        ]
        assert pinyin('长', heteronym=False) == [['zhǎng']]
        assert pinyin('乐', heteronym=False) == [['lè']]

    def test_polyphonic_candidates_stay_grouped_on_single_char_span(self):
        text = '长ab乐'
        groups = pinyin(text, heteronym=True, errors='default')
        assert groups == [
            ['zhǎng', 'cháng'], ['ab'], ['lè', 'yuè'],
        ]

        spans = build_editor_spans(text)
        assert [(s.start, s.end, s.text, s.kind) for s in spans] == [
            (0, 1, '长', 'han'),
            (1, 3, 'ab', 'non_han'),
            (3, 4, '乐', 'han'),
        ]
        # 两个多音字的候选列表各自整体挂在自己的字符区间上。
        assert spans[0].candidates == ('zhǎng', 'cháng')
        assert spans[2].candidates == ('lè', 'yuè')

        han_spans = [span for span in spans if span.kind == 'han']
        han_char_count = sum(1 for ch in text if RE_HANS.match(ch))
        assert len(han_spans) == han_char_count == 2
        assert_spans_anchored(spans, text)

    def test_polyphonic_candidates_can_be_misrouted_by_output_index(self):
        """候选面板若按输出下标取候选，会把「长」的读音展示给字母 'b'。"""
        text = CANDIDATE_TEXT
        groups = pinyin(text, heteronym=True)
        assert groups == [
            ['nǐ'], ['hǎo'], ['ab'],
            ['zhǎng', 'cháng'], ['，'], ['lè', 'yuè'],
        ]

        naive = align_by_output_index(text, groups)
        # 输出第 3 组（下标 3）是「长」的多音字候选，却被贴到原文第 3 位 'b'。
        assert naive[3].text == 'b'
        assert naive[3].candidates == ('zhǎng', 'cháng')
        # 原文第 4 位的「长」拿到逗号组；第 5 位的逗号拿到「乐」的候选。
        assert naive[4].text == '长'
        assert naive[4].candidates == ('，',)
        assert naive[5].text == '，'
        assert naive[5].candidates == ('lè', 'yuè')
        # 末尾的「乐」被 zip 截断，完全没有锚点。
        assert all(anchor.text != '乐' for anchor in naive)

        # 区间感知链路中，每个多音字候选组都属于正确的原文区间。
        spans = build_editor_spans(text)
        chang = next(span for span in spans if span.text == '长')
        comma = next(span for span in spans if span.text == '，')
        le = next(span for span in spans if span.text == '乐')
        assert (chang.start, chang.end) == (4, 5)
        assert chang.candidates == ('zhǎng', 'cháng')
        assert (comma.start, comma.end) == (5, 6)
        assert comma.candidates == ('，',)
        assert (le.start, le.end) == (6, 7)
        assert le.candidates == ('lè', 'yuè')

        # 候选面板选择「长」的第二个读音 cháng 时，取自「长」自己的候选组。
        assert chang.candidates[1] == 'cháng'
        assert_spans_anchored(spans, text)

    @pytest.mark.parametrize('word, expected', [
        ('长短', [['cháng'], ['duǎn']]),
        ('长大', [['zhǎng'], ['dà']]),
        ('音乐', [['yīn'], ['yuè']]),
        ('中心', [['zhōng', 'zhòng'], ['xīn']]),
    ])
    def test_phrase_context_readings_are_public_heteronym_semantics(
            self, word, expected):
        # 词语库按词给出语境读音（组粒度仍是每字一组；条目本身含多个读音时
        # heteronym 才展开候选）。输入框展示必须尊重这套公开的分词/词库语义。
        assert pinyin(word, heteronym=True) == expected

        spans = build_editor_spans(word)
        assert [span.text for span in spans] == list(word)
        assert flatten_span_candidates(spans) == expected
        assert_spans_anchored(spans, word)

    def test_style_conversion_keeps_span_granularity(self):
        text = '长ab乐'
        groups = pinyin(text, style=Style.NORMAL, heteronym=True)
        assert groups == [['zhang', 'chang'], ['ab'], ['le', 'yue']]

        spans = build_editor_spans(text, style=Style.NORMAL)
        assert [(s.start, s.end) for s in spans] == [(0, 1), (1, 3), (3, 4)]
        assert spans[0].candidates == ('zhang', 'chang')
        assert spans[2].candidates == ('le', 'yue')


# ---------------------------------------------------------------------------
# 4. 区间感知接入链路的契约与防回退保护
# ---------------------------------------------------------------------------

class TestSpanAwareChainContract(object):

    @pytest.mark.parametrize(
        'policy',
        [
            pytest.param('default', id='errors-default'),
            pytest.param('ignore', id='errors-ignore'),
            pytest.param('replace', id='errors-replace'),
            pytest.param(list, id='callback-per-char-list'),
            pytest.param(lambda chars: '[' + chars + ']',
                         id='callback-return-string'),
            pytest.param(lambda chars: [[c, c.upper()] for c in chars],
                         id='callback-nested-candidates'),
        ],
    )
    def test_span_assembly_groups_match_single_whole_text_call(self, policy):
        """参考装配（逐段调用）拼回的组必须与整串一次调用的公开结果完全一致。"""
        text = MIXED_TEXT
        whole_groups = pinyin(text, heteronym=True, errors=policy)
        spans = build_editor_spans(text, heteronym=True, errors=policy)

        assert flatten_span_candidates(spans) == whole_groups
        assert_spans_anchored(spans, text)

    def test_presegmented_list_input_is_supported_with_boundaries(self):
        # 库文档明确支持把自行分词后的列表传入；列表路径与字符串路径结果一致，
        # 接入方可以用「自己的分词区间 + 列表入参」保留定位信息。
        text = MIXED_TEXT
        pieces = seg(text)
        assert pieces == ['你好', 'ab，', '世', '界']
        assert pinyin(pieces, heteronym=True, errors='default') == \
            pinyin(text, heteronym=True, errors='default')

    def test_raw_call_succeeds_when_granularity_is_unanchorable(self):
        """正常返回不应掩盖定位丢失：库调用成功，问题只在装配层暴露。"""

        def business_callback(chars):
            if chars == 'ab':
                return ['x', 'y', 'z']  # 2 个字符的段返回 3 个组
            return [chars]

        text = '你好ab'
        groups = pinyin(text, heteronym=True, errors=business_callback)
        assert groups == [['nǐ'], ['hǎo'], ['x'], ['y'], ['z']]
        assert len(text) == 4
        assert len(groups) == 5  # 调用方拿到的是一个完全正常的列表

        # 区间装配层无法把 3 个组映射回 2 个字符，必须显式报定位失败。
        with pytest.raises(AlignmentLostError):
            build_editor_spans(text, callback=business_callback)

    def test_renderer_raises_instead_of_guessing_for_ambiguous_callback(self):
        def business_callback(chars):
            if chars == 'ab':
                return ['x', 'y', 'z']
            return [chars]

        with pytest.raises(AlignmentLostError):
            build_editor_spans('你好ab', callback=business_callback)

    def test_offsets_count_python_code_points_including_supplementary(self):
        # 偏移按 Python 码位计算（与 len(str) 一致），扩展平面字符不被拆成
        # 两个代理项；该用例同时确认 emoji 走非汉字策略并整段锚定。
        text = '你😀好'
        spans = build_editor_spans(text)
        assert [(s.start, s.end, s.text) for s in spans] == [
            (0, 1, '你'), (1, 2, '😀'), (2, 3, '好'),
        ]
        assert spans[1].candidates == ('😀',)
        assert_spans_anchored(spans, text)
