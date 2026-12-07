# 轻声拼音检索键编码约定分析

> 面向朗读标注应用：把轻声（neutral tone）显式编码进拼音检索键，同时兼容旧的
> 「数字声调键 + 带调展示文本」数据，且不把原文中的数字误判为读音。
>
> 分析对象：本仓库 `pypinyin` 0.55.0（数据源 pinyin-data v0.15.0 /
> phrase-pinyin-data v0.15.0，见 `CHANGELOG.rst:5`）。
> 文中所有输出均在本机用仓库源码实测；相关测试
> `tests/contrib/test_neutral_tone.py` 与 `tests/contrib/test_tone_convert.py`
> 共 **214 项全部通过**。

---

## 1. 结论速览

1. **python-pinyin 对轻声只有一种数据层约定：轻声 = 不带任何声调标记的裸音节**
   （如 `shang`、`le`、`de`、`zi`、`men`、`er`）。字典与词库 JSON 如此编码，
   官方文档明确说明默认结果不标识轻声（`docs/usage.rst:41`）。
2. **显式轻声标记 `5` 是输出层（数字风格）的可选约定**：传
   `neutral_tone_with_five=True` 后，仅 `TONE2 / TONE3 / FINALS_TONE2 /
   FINALS_TONE3` 四种数字风格会在原本没有声调数字的 token 上补 `5`
   （`pypinyin/contrib/neutral_tone.py:45-73`）。`TONE`（带调展示文本）、
   `NORMAL`、`FINALS`、`FINALS_TONE` 不受该参数影响——**带调展示里轻声永远是
   裸形，不存在"轻声符号"**。
3. **一个拼音 token 只有一个声调槽**：`1–4` 是四声，`5` 是轻声；`5` 与
   `1–4` 不会同时出现在同一音节中（Mixin 见到已有数字就跳过）。旧约定中的
   `0`（tone 0）只在 `tone2_to_tone` 反向还原调号时被兼容剥离，库本身从不
   产出 `0`，新键不应使用。
4. **不存在"对旧键字符串无差别追加 `5`"这一条安全的迁移规则**。旧键里的裸
   token 至少有三种语义来源：库约定的轻声、被 `NORMAL` 之类风格去掉声调的
   有声调音节、以及 `errors='default'` 原样保留的原文片段（可能是数字）。
   盲补会把 `zhong`（中，zhōng）误判成轻声、把原文数字 `3` 卷进读音槽。
5. **但可以用"一套共享 token 文法 + 基于对齐双字段（旧数字键 + 保留的带调
   展示文本）的统一规范化管线"完成迁移**。真正的字符串补写动作只有一条：
   `旧数字键无调号 且 同位带调展示文本也无调号 → body + '5'`；其余情况是
   形状规范化或从展示文本恢复声调。第 4 节给出经过断言验证的决策表与参考
   实现。
6. **整音节键与韵母键可以共享的只有"声调标记层"解析**（单数字声调槽文法、
   `5` 的语义、标调位置规则、`v/ü` 归一）；**音段层不能共享手写解析**：
   韵母键经过声母切分与《汉语拼音方案》还原（`ju1→v1`、`xue2→ve2`、
   `wo3→uo3`），同一韵在两类键里的字母串可能不同。韵母键必须由
   `Style.FINALS_TONE3` / `to_finals_tone3()` 从同一规范音节键派生。
7. 建议新索引格式统一为 **TONE3 收尾数字 + `5` 轻声 + 默认 `v` 表示 `ü`**
   的逐 token 键（见第 6 节规格），并给每条记录带 `key_schema` 版本；读路径
   同时接受 v1 裸形（在"数字风格键"命名空间内裸形 ⇒ 轻声）与 v2 `x5`，
   查询展开等价集 `x5 ↔ x`。

---

## 2. python-pinyin 在各输出用途上的编码约定

### 2.1 数据层：轻声以"无调号"存在

`pypinyin/pinyin_dict.json`（单字，41,923 字 / 53,457 条读音）与
`pypinyin/phrases_dict.json`（47,111 词）由上游 pinyin-data 的带调数据
生成（生成器 `gen_pinyin_dict.py:17-25` 直接保留 `zhōng` 这类带调拼写）。
轻声读音在数据中就是没有调号的纯字母串，实测：

| 字/词 | 数据中的读音（节选） | 轻声裸形 |
|---|---|---|
| 了 | `le,liǎo,liào` | `le`（助词） |
| 的 | `de,dī,dí,dì` | `de` |
| 吗 / 呢 / 吧 | `ma,má,mǎ` / `ne,ní,nǐ,nī` / `ba,bā,pā` | `ma` `ne` `ba` |
| 裳（衣裳） | 单字 `shang,cháng`；词库 `衣裳=[['yī'],['shang']]` | `shang` |
| 们（我们） | 词库 `我们=[['wǒ'],['men']]` | `men` |
| 子（桌子） | `桌子=[['zhuō'],['zi']]` | `zi` |
| 头（石头） | `石头=[['shí'],['tou']]` | `tou` |
| 儿（男孩儿） | 分词结果 `男/孩/儿`，儿作后缀读裸 `er` | `er` |

对单字库全量扫描：53,457 条读音中只有 **121 个不同的裸读音**，逐一抽查均为
轻声/弱读形式或其异写，例如 `shi`（匙，钥匙）、`li`（里，这里）、`bian`
（边，后缀）、`da`（瘩，疙瘩）、`la`（拉/啦，语气）、`a`（啊）、`yo`
（哟）、`lo`（咯）、`zan`（咱）、`bei`（呗）、`lou`（喽）、`lei`（嘞）。

> 关键含义：**在 pypinyin 自己的数据与默认数字输出里，"裸音节"是轻声的
> 编码**；但裸字符串本身不自带"我是轻声"的标记——一旦脱离"这是 pypinyin
> 数字风格输出"或"这是字典对齐读音"的命名空间，裸形也可能只是被去掉声调的
> `NORMAL` 键。这个区分正是迁移规则不能只看字符串的原因。

### 2.2 输出风格层：同一读音的八种表面

`Style` 枚举见 `pypinyin/constants.py:71-109`。下表为仓库源码实测
（`lazy_pinyin(..., neutral_tone_with_five=...)`）：

| 输出用途 | 风格（枚举值） | 有声调例（中/钟） | 旧默认：轻声（衣裳） | 开启 `neutral_tone_with_five=True` |
|---|---|---|---|---|
| 带调展示文本 | `TONE` (1) | `zhōng` | `shang` | `shang`（**flag 无效**） |
| 数字声调，数字嵌在标调元音后 | `TONE2` (2) | `zho1ng` | `shang` | `sha5ng` |
| 数字声调，数字在音节末尾 | `TONE3` (8) | `zhong1` | `shang` | `**shang5**` |
| 无声调键 | `NORMAL` (0) | `zhong` | `shang` | `shang`（**flag 无效**） |
| 韵母·带调展示 | `FINALS_TONE` (6) | `ōng` | `ang` | `ang`（**flag 无效**） |
| 韵母·数字内嵌 | `FINALS_TONE2` (7) | `o1ng` | `ang` | `a5ng` |
| 韵母·数字收尾 | `FINALS_TONE3` (9) | `ong1` | `ang` | `**ang5**` |
| 韵母·无声调 | `FINALS` (5) | `ong` | `ang` | `ang` |
| 声母 | `INITIALS` (3) | `zh` | `sh`（裳的声母） | 同左 |

更多实测矩阵（与 `tests/contrib/test_neutral_tone.py:67-101` 的参数化期望
完全一致）：

```text
好了   TONE3  off=['hao3','le']        on=['hao3','le5']
       FINALS_TONE3 off=['ao3','e']     on=['ao3','e5']
我们   TONE2  off=['wo3','men']         on=['wo3','me5n']
       FINALS_TONE2 off=['uo3','en']    on=['uo3','e5n']
桌子   TONE3  off=['zhuo1','zi']       on=['zhuo1','zi5']
男孩儿 TONE3  off=['nan2','hai2','er']  on=['nan2','hai2','er5']
       TONE2  off=['na2n','ha2i','er']  on=['na2n','ha2i','e5r']
好吧   FINALS_TONE2 off=['a3o','a']    on=['a3o','a5']
```

特殊音节也遵守同一槽位规则：`嗯`→`n2`、`呣`→`m2`（带数字，Mixin 跳过）；
`啊`默认首读裸 `a`，开启后 `a5`。`嗯/呣` 的韵母风格结果为空串
（`FINALS_TONE3 == ''`，因为鼻音没有韵母，见 `pypinyin/style/_utils.py:89-99`
的 `_NO_FINALS_SYMBOLS` 与 Mixin 的空串早退 `neutral_tone.py:59-60`）——
这类 token 的整音节键有效，韵母键应表示为"无韵"而不是轻声。

### 2.3 机制：`5` 是怎么补进去的，以及它和已有声调的关系

调用链：

- `pinyin()` / `lazy_pinyin()` 把参数收进 `UltimateConverter(
  v_to_u=..., neutral_tone_with_five=...)`（`pypinyin/core.py:279-282`、
  `:384-386`）。
- 风格转换后，`UltimateConverter.post_convert_style` 再挂
  `NeutralToneWith5Mixin` 做后处理（`pypinyin/converter.py:367-371`）。
- Mixin 的规则（`pypinyin/contrib/neutral_tone.py:49-73`）：
  1. 只对 `NUMBER_TONE = (TONE2, TONE3, FINALS_TONE2, FINALS_TONE3)` 生效；
  2. 转换结果为空则原样返回；
  3. **只要结果里已有任意数字，直接返回**——即真实声调 `1–4` 永远优先，
     `5` 不会叠在已有声调上；
  4. 收尾形（`TONE3/FINALS_TONE3`）直接末尾追加 `5`；
  5. 内嵌形（`TONE2/FINALS_TONE2`）用 `right_mark_index()` 找到标调位置，
     把 `5` 插到该元音之后（`shang` → 标在 `a` 上 → `sha5ng`；
     `er` → `e5r`；单元音 `a` → `a5`）。

标调位置规则在 `pypinyin/style/_tone_rule.py:31-58`：有 `a` 标 `a`；
没 `a` 找 `o/e`；`iu/ui` 标靠后的元音；再按 `i/u/v/ü`、`n/m/ê` 顺序。
这与带调文本的标调位置是同一套规则，所以 `5` 的插入位置天然正确。

反向/互转由 `pypinyin/contrib/tone_convert.py`（转引自
`pypinyin/style/_tone_convert.py`）提供，实测等价类：

```text
shang  ≡  shang5  ≡  sha5ng   ──to_tone──▶  'shang'   （轻声在展示层无调号）
shang5 / sha5ng / shang        ──to_tone3(flag=True)──▶ 'shang5'   （幂等）
zhong1 ≡ zho1ng ≡ zhōng       ──to_tone──▶ 'zhōng'
ju1    ──to_finals_tone3──▶ 'v1'；xue2 ──▶ 've2'；lve4 ──▶ 've4'
```

两个对迁移很重要的实现细节：

- `to_tone2()` / `to_tone3()` / `to_finals_tone2/3()` 在入口都会
  **先 `pinyin.replace('5', '')`**（`_tone_convert.py:108`、`:148`、`:261`、
  `:294`），再按 `neutral_tone_with_five` 决定是否重新补 `5`。这是 0.48.0
  修复"输入含 5 时格式错乱"后的约定（`CHANGELOG.rst:101-121`）：
  **`5` 被当作规范的轻声槽位值参与规范化，而不是普通字符**；因此
  `shang5`、`sha5ng` 反复转换都幂等收敛到同一形态。
- `tone2_to_tone()` 还原带调时会同时删掉 `5` 和 `0`
  （`_tone_convert.py:444`：`.replace('5', '').replace('0', '')`）。
  说明 `0`（传统"声调 0/轻声"写法）是库在读取侧容忍的旧标记；但声调移动
  正则 `RE_TONE3 = ^([a-zêü]+)([1-5])([a-zêü]*)$`
  （`pypinyin/style/_constants.py:93`）只认 `1–5`，喂 `shang0` 做
  `to_tone3` 会得到形状别扭的 `sha0ng`（实测）。**新键统一用 `5`，
  `0` 只在旧键读取兼容里映射为 `5`。**

### 2.4 一个 token 的含义由什么决定

对规范的数字 token，含义 = **字母体（orthographic body）+ 唯一声调槽的值**：

| 声调槽 | 含义 | 展示层（TONE）表现 | 索引语义 |
|---|---|---|---|
| `1`–`4` | 阴/阳/上/去声 | 对应位置带调符号（`zhōng` 等） | 声调敏感精确匹配 |
| `5` | 轻声（无固定调值，弱读） | 裸形（`shang`、`le`） | 显式轻声，与 `1–4` 互斥 |
| 无数字（裸字母） | **取决于命名空间**：pypinyin 默认数字输出/字典读音 ⇒ 轻声；`NORMAL` 产物 ⇒ 声调被剥离、信息缺失；非拼音字符串 ⇒ 原文片段 | 有调号则可反推声调；无调号即轻声 | 旧键兼容解析 + 迁移判定的核心歧义点 |
| `0` | 旧约定轻声 | 裸形 | 仅读取兼容，归一到 `5` |
| 槽位外的数字/多数字/非字母 | 不符合拼音 token 文法 | — | 判定为原文片段或脏数据，不参与读音解析 |

另外注意 `v` 与 `ü`：默认 `v_to_u=False` 时数字风格用 ASCII `v` 表示 `ü`
（`绿→lv4`、`略→lve4`），`v_to_u=True` 才输出 `ü`（`lü4`、`lüe4`）。
检索键建议固定默认的 `v` 约定（纯 ASCII、对索引/分词/正则最友好），并在
schema 元数据中记录。

---

## 3. 原文数字为什么必须与读音槽隔离

应用的原始文本里常有数字（`第3个`、`2个`、`2024年`、`A级`）。python-pinyin
对无拼音字符的默认策略是 `errors='default'`：**原样保留，并把连续的非汉字
片段聚成一个输出项**，但嵌套列表仍保留逐字对齐（`docs/usage.rst:49-57`）：

```text
pinyin('第3个', style=TONE3, neutral_tone_with_five=True)
  -> [['di4'], ['3'], ['ge4']]          # 原文数字 '3' 是独立的 nopinyin 项
pinyin('2024年', style=TONE3, ...)
  -> [['2024'], ['nian2']]
pinyin('第3个', errors='replace', ...)
  -> [['di4'], ['33'], ['ge4']]          # '3' 的 Unicode 码位十六进制是 33
pinyin('2个', errors='replace', ...)
  -> [['32'], ['ge4']]                   # '2' -> U+0032 -> '32'
```

这正是"原文数字被误当读音"的两条路径：

1. **解析路径**：库内部取声调数字用的是"第一个数字"
   （`_get_number_from_pinyin`，`_tone_convert.py:562-568`，
   `_re_number = re.compile(r'\d')`），它假设输入是**单个拼音 token**。
   对原文片段或被拍平的混合串会误判，实测：

   ```text
   '3'        -> findall(\d)=['3']      （和三声数字完全同形）
   '2024'     -> 首个数字 '2'
   '33'/'32'  -> 首个数字 '3'            （errors='replace' 的产物）
   'di43ge4'  -> tc.to_tone3(...) = 'dige4'
       # 拍平拼接 'di4'+'3'+'ge4' 后，所有数字被当声调数字剥掉，
       # 只保留第一个 '4' 作为整个"音节"的声调，对齐彻底丢失
   ```

2. **迁移路径**：若用"见到数字就当声调 / 给无数字 token 补 5"的字符串规则，
   原文数字项要么被跳过、要么被拼接污染（详见 4.2 的反例）。

**隔离原则（应在应用侧实现，pypinyin 不负责键格式）**：

- 键的构建单位是**带原文 span 对齐的 token 数组**，不要把整句 `pinyin()`
  结果与原文拼接成一个扁平字符串再做正则；
- 每个候选 token 先过拼音 token 文法（第 4.1 节），只有合法拼音 token 才允许
  解析声调槽；`3`、`2024`、`33`、`A`、标点等一律归入 `raw_text` 字段，
  拼音键置空；
- 若必须产出扁平键，使用显式分隔符（空格或 `-`，与 `pypinyin.slug` 的
  `-` 约定一致，`core.py:285-326`），并规定 token 内唯一允许的数字是
  声调槽 `[1-5]`；
- 对含数字/字母的原文，优先用 `errors='ignore'` 或自定义 callable 把无拼音
  字符映射到安全占位（如 `<num>`），避免 `errors='replace'` 产出纯数字
  码位串；原文数字的检索需求由独立的 `raw_text` 字段承担。

---

## 4. 旧数据迁移：能否用一条统一的字符串补写规则？

### 4.1 先定义共享的 token 文法（迁移与读取共用）

建议在应用内实现一个很小的标记层（pypinyin 没有公开的"键解析器"，
`_get_number_from_pinyin` 是私有且"取第一个数字"的单 token 假设）：

```python
import re

LETTERS = r"[a-zêüv]"          # 默认 v_to_u=False：ü 已写成 v；若开启 ü 输出则保留 ü
# v2 规范形：字母体 + 可选的、位于末尾的单个声调数字 1..5
CANON_RE = re.compile(rf"^(?P<body>{LETTERS}+)(?P<tone>[1-5])?$")
# 旧 TONE2 形：单个声调数字嵌在字母之间（pypinyin 的 RE_TONE3 同一思路）
INLINE_RE = re.compile(rf"^(?P<pre>{LETTERS}*)(?P<tone>[1-5])(?P<post>{LETTERS}*)$")
# 旧 0 约定（仅读取兼容）
ZERO_RE   = re.compile(rf"^(?P<body>{LETTERS}+)0$|^(?P<pre>{LETTERS}*)0(?P<post>{LETTERS}*)$")

def parse_marker(token):
    """返回 (kind, body, tone)；tone ∈ {'1'..'5','0',None}。
    只解析声调标记槽，不做声母/韵母音段解释（见第 5 节边界）。"""
    if not isinstance(token, str) or not token:
        return "non_pinyin", None, None
    m = CANON_RE.match(token)
    if m:
        return ("canonical" if m.group("tone") else "bare"), m.group("body"), m.group("tone")
    m = INLINE_RE.match(token)
    if m and (m.group("pre") + m.group("post")):   # 纯数字 '3' 不算拼音 token
        return "inline_tone2", m.group("pre") + m.group("post"), m.group("tone")
    m = ZERO_RE.match(token)
    if m:
        body = m.group("body") or (m.group("pre") + m.group("post"))
        if body:
            return "legacy_zero", body, "0"
    return "non_pinyin", None, None
```

该解析对整音节键和韵母键**同构适用**，实测：

```text
shang5 -> ('canonical','shang','5')   ang5 -> ('canonical','ang','5')
zhong1 -> ('canonical','zhong','1')  ong1 -> ('canonical','ong','1')
shang  -> ('bare','shang',None)      ang  -> ('bare','ang',None)
sha5ng -> ('inline_tone2','shang','5') a5ng -> ('inline_tone2','ang','5')
zho1ng -> ('inline_tone2','zhong','1')
shang0 -> ('legacy_zero','shang','0')
'3' / '2024' -> ('non_pinyin',None,None)
```

### 4.2 为什么"一条无差别补 5 的字符串规则"不成立

把"补写规则"理解为 `对所有没有数字的 token 尾部追加 5`，在旧数据上的实测
反例（参考实现断言已全部验证通过）：

| 旧 token | 盲补结果 | 问题 |
|---|---|---|
| `zhong`（旧键若存的是 `NORMAL` 或被裁掉声调的键，对应"中" zhōng） | `zhong5` | 把一声字误改成轻声；新解析器会把它合法地读成轻声 |
| `A`（原文 `A级` 的拉丁片段，`errors='default'` 透传） | `A5` | 伪造出一个拼音 token；严格文法下虽可识别为非法，但索引已被污染 |
| `shang`（衣裳的轻声） | `shang5` | **唯一正确的情形**——但规则无法从字符串本身区分它与上一行的 `zhong` |
| `zho1ng`（旧 TONE2 内嵌形） | 因已含数字被跳过 | 形状仍是内嵌式，进入以收尾文法为准的 v2 索引后解析错位 |
| `3` / `2024` / `33` | 规则按"无数字"或"首数字"分支处理 | 原文数字被纳入声调槽（见第 3 节） |

根本原因：**裸形的语义不在字符串里，而在它来自哪个字段、与哪条带调展示
对齐**。团队恰好保留了两个可交叉验证的字段——旧数字声调键与带调展示文本，
这使判定可以做到确定性。

### 4.3 可行的统一迁移规则：文法归一 + 对齐双字段判定

对每条标注记录按 **token 对齐**逐格迁移（不要重新跑整句分词，应用自己的
标注读音才是真值；pypinyin 在此只承担规范化与校验）。决策表：

| 旧数字键 `num_key` 解析结果 | 同位 `tone_display`（保留的 TONE 文本） | 语义判定 | v2 规范整音节键 |
|---|---|---|---|
| 非拼音文法（纯数字/年份/拉丁/标点） | 原文片段 | 原文内容，**不进拼音键命名空间** | `null`，原文入 `raw_text` |
| 含 `1–4`（收尾或内嵌） | 任意 | 有声调读音（若旧键开了变调，数字即变调后调值，原样保留） | `tc.to_tone3(num_key, neutral_tone_with_five=True)` 归一为收尾形 |
| 含 `5` | 无调号 | 已是显式轻声 | 幂等规范化为 `body5` |
| 含 `0` | 无调号 | 旧约定轻声 | `body + '5'` |
| 裸字母 | 含调号（`zhōng` 等） | 旧键丢了声调（`NORMAL`/裁剪产物） | `tc.to_tone3(tone_display)` 从展示文本**恢复**声调（`zhong→zhong1`），**不得补 5** |
| 裸字母 | 无调号 | 轻声（库约定 + 双字段双重无调号） | **`body + '5'`（唯一的补写动作）** |

参考实现（完整可运行版本及断言在分析过程中以临时脚本验证，核心如下）：

```python
from pypinyin.contrib import tone_convert as tc
import re

DIACRITIC_RE = re.compile(r"[āáǎàēéěèōóǒòīíǐìūúǔùǖǘǚǜńňǹḿm̄m̀êếê̌ề]")

def display_tone_digit(display_token):
    """带调展示文本里的 1..4；无调号（轻声/非拼音）返回 None。"""
    if not display_token or not DIACRITIC_RE.search(display_token):
        return None
    _, _, tone = parse_marker(tc.to_tone3(display_token))
    return tone if tone in "1234" else None

def migrate_token(num_key, tone_display):
    """返回 (v2_syllable_key 或 None, 决策说明)。"""
    kind, body, tone = parse_marker(num_key)
    if kind == "non_pinyin":
        return None, ("source_fragment", num_key)
    if kind == "legacy_zero":
        return body + "5", ("legacy-0->5", num_key)
    if tone is not None:                      # 已有 1..5：声调槽优先
        return tc.to_tone3(num_key, neutral_tone_with_five=True), ("keep-tone", num_key)
    if display_tone_digit(tone_display) is not None:
        return tc.to_tone3(tone_display), ("recover-tone-from-display", num_key)
    return body + "5", ("neutral-append-5", num_key)   # 唯一的统一补写

def final_key_of(syllable_key):
    """韵母键不从整音节键手写剥声母，走库的严格韵母管线。"""
    return tc.to_finals_tone3(syllable_key, strict=True,
                              neutral_tone_with_five=True)
```

用一条混合旧记录实测迁移结果（断言全部通过）：

```text
我  old=wo3    display='wǒ'  -> syllable='wo3'     final='uo3'   [keep-tone]
们  old=men     display='men' -> syllable='men5'    final='en5'   [neutral-append-5]
第  old=di4    display='dì'  -> syllable='di4'     final='i4'    [keep-tone]
3   old=3       display='3'   -> syllable=None       final=None    [source-fragment]
个  old=ge4    display='gè'  -> syllable='ge4'     final='e4'    [keep-tone]
中  old=zhong  display='zhōng' -> syllable='zhong1' final='ong1' [recover-tone-1-from-display]
裳  old=shang   display='shang' -> syllable='shang5' final='ang5' [neutral-append-5]
儿  old=er      display='er'  -> syllable='er5'     final='er5'   [neutral-append-5]
```

**对题面问题的直接回答**：

- "一条统一的字符串补写规则"若指**无差别追加 `5`**——不能，它无法区分
  轻声裸形与丢调裸形/原文片段，且无法处理 TONE2 内嵌形与 `0` 旧标；
- 若指**一条统一的迁移规则**——可以，即上述"统一文法解析 → 按对齐双字段
  分类 → 统一发射 v2 规范键"的管线；其中补写动作收敛为一条
  `双无调号 ⇒ body+'5'`。这不是纯字符串规则，而是**带语义判定的规范化
  规则**；语义信号来自团队已保留的带调展示文本与 token 对齐，不需要新数据。

### 4.4 启用轻声选项后识别旧键的读路径

建议存储与读取双轨：

1. **新写入**：一律生成 v2 键（`x5` 显式轻声），并写
   `key_schema: "pypinyin-tone3-5-v2"`、`orthography: "v"`、
   `strict: true`、`neutral_tone_with_five: true`、以及生成时的
   `tone_sandhi` 配置。
2. **批量迁移旧行**：用 4.3 规则回填 v2 键与韵母键；迁移是确定性的，可重跑、
   可按 `to_tone(v2_key)` 与保留展示文本的归一结果做往返校验
   （`to_tone('shang5') == 'shang'`、`to_tone('zhong1') == 'zhōng'`）。
3. **未迁移/历史快照的读兼容**：解析器按记录的 schema 版本分派；对 v1
   数字风格键，按库约定把"合法拼音裸 token"解释为轻声（这正是 pypinyin
   默认 `TONE3` 输出 `['yi1','shang']` 的语义）；同时查询侧做等价展开：

   ```python
   def lookup_equivalents(query_key):
       kind, body, tone = parse_marker(query_key)
       if kind == "non_pinyin":
           return [query_key]          # 原文片段走 raw_text 字段，不在此匹配
       if tone == "5":
           return [query_key, body]    # 新 x5 也能命中未迁移的旧裸键 x
       if kind == "bare":
           return [body + "5", body]   # 裸查询覆盖新键 x5 与旧键 x
       return [query_key]              # 1..4 声调精确
   ```

   已验证：`shang5 → ['shang5','shang']`、`shang → ['shang5','shang']`、
   `zhong1 → ['zhong1']`、`'3' → ['3']`。
4. **前置审计**：抽样确认旧"数字声调键"字段确实是数字风格（有声调音节必带
   `1–4`）。若部分旧键其实是 `NORMAL`（全裸、无调），则该字段自身无法恢复
   声调，必须依赖同记录的带调展示文本（4.3 第 4 行）；展示文本也缺失的记录
   应标记为"声调不可恢复"，不要用补 `5` 掩盖。
5. 若旧数据曾用 `tone_sandhi=True` 生成，数字反映变调后调值（如 `你好`
   `ni2`）；迁移保留键内数字即可，不要用未开变调的库结果覆盖。

---

## 5. 整音节键与韵母键：共享解析范围的边界

### 5.1 可以共享：声调标记层（marker layer）

两类键在 v2 格式下都是"字母体 + 末尾声调数字"，且由同一条
`NeutralToneWith5Mixin` / 同一套声调规则产出，因此以下部分可以、也应当共享：

- **声调槽文法与解析**：`parse_marker()`（4.1）同时适用
  `shang5`/`ang5`、`zhong1`/`ong1`；pypinyin 自身就用同一个
  `RE_TONE3` 正则解析收尾与内嵌两种数字位置（`pypinyin/style/tone.py:28`
  的 `RE_TONE3.sub(r'\1\3\2', ...)` 同时完成 TONE2→TONE3 移位）。
- **`5` 的语义与优先级**：轻声独占声调槽、与 `1–4` 互斥、已有数字不补。
- **内嵌形的标调位置算法** `right_mark_index()`：整音节 TONE2 与韵母
  FINALS_TONE2 共用（`neutral_tone.py:69` 调用的就是它）。
- **规范化与互转引擎**：`tone_convert` 的 `to_tone3/to_tone2/to_tone/
  to_normal` 对两类 token 的标记层都可用。
- **正字归一与 token 纪律**：固定 `v` 代 `ü`、小写、token 间显式分隔、
  一个 token 至多一个声调数字。

### 5.2 不能共享：音段切分与音系还原（segmentation layer）

整音节键保留声母和**表面拼写**；韵母键是 `get_finals(strict=...)` 的产物
（`pypinyin/style/_utils.py:33-65`），strict 模式先执行
`convert_finals()`（`pypinyin/standard.py:154-161`）还原《汉语拼音方案》
的规范韵母，再剥声母并用 `_FINALS` 表校验。还原规则包括：

- 零声母：`yi→i`、`ya→ia`、`wu→u`、`wa→ua`、`yu→ü`、`yue→üe`、
  `yuan→üan`、`yun→ün`（`standard.py:67-113`）；
- `j/q/x` 与 `ü` 相拼省略两点：`ju→jü`、`xue→xüe`、`yu→ü`
  （`standard.py:116-124`，正则 `UV_RE` 在 `:28-29`）；
- 省写：`iu→iou`、`ui→uei`、`un→uen`（`standard.py:127-151`）；
- `n/l` 后保留 `ü`：`nü`、`lü`，在默认 `v` 约定下写作 `nv`、`lv`；
- 非 strict 模式把 `y/w` 当声母、放宽 `yo`、`ng` 等特例（`_utils.py:51-64`）。

实测同一字的两类键（默认 `strict=True, v_to_u=False`）：

| 字 | 整音节键 `Style.TONE3` | 韵母键 `Style.FINALS_TONE3` | 差异原因 |
|---|---|---|---|
| 居 | `ju1` | `v1` | `j` 后表面 `u` 实为 `ü`，韵母层规范为 `ü`→`v` |
| 学 | `xue2` | `ve2` | `xue` 还原为 `xüe`，韵母 `üe`→`ve` |
| 略 | `lve4` | `ve4` | `l` 后 `ü` 不省点，`üe`→`ve` |
| 绿 | `lv4` | `v4` | 韵母 `ü`→`v` |
| 我 | `wo3` | `uo3` | 零声母 `w` 还原为 `u` + `o` |
| 你 | `ni3` | `i3` | 剥声母 `n` |
| 好 | `hao3` | `ao3` | 剥声母 `h` |
| 裳（轻） | `shang5` | `ang5` | 常规切分 |
| 儿（轻） | `er5` | `er5` | 零声母韵母 `er` |

由此得到两条明确边界：

1. **标记解析共享到 `(body, tone)` 为止**。`parse_marker('ju1')` 的 body 是
   `ju`，`parse_marker('v1')` 的 body 是 `v`——两者标记层同构、音段层却指
   向同一韵 `ü`；反过来，韵母键 `u1` 脱离上下文可能是韵 `u`（布 `bu4` 的
   韵母），也可能是 `ju1` 经表面切分前的形态。**不能用同一个"剥声母"正则
   同时解释两类键的 body。**
2. **派生与查询都走库管线**：从规范整音节键生成韵母键用
   `tc.to_finals_tone3(syllable_key, strict=True, neutral_tone_with_five=True)`
   （实测 `ju1→v1`、`xue2→ve2`、`shang5→ang5`）；直接从汉字生成则用
   `lazy_pinyin(han, style=Style.FINALS_TONE3, ...)`。韵母检索 query 也
   必须经过同一归一，保证 strict / `v_to_u` 配置一致。应用自写的切分只可
   用于展示或调试，不要作为索引的解析权威。

### 5.3 建议的键存储形态

每个标注 token 平行保存、按同一索引对齐：

```json
{
  "schema": "pypinyin-key/2",
  "strict": true,
  "orthography": "v",
  "neutral_marker": "5",
  "tokens": [
    {"span": [0, 1], "raw": "我", "display_tone": "wǒ",
     "syllable_key": "wo3", "final_key": "uo3"},
    {"span": [1, 2], "raw": "们", "display_tone": "men",
     "syllable_key": "men5", "final_key": "en5"},
    {"span": [3, 4], "raw": "3", "display_tone": "3",
     "syllable_key": null, "final_key": null, "namespace": "raw_text"}
  ]
}
```

- 整音节检索走 `syllable_key`（精确/前缀/多音节分词由应用索引决定）；
- 韵部检索走 `final_key`；二者共享第 4.1 的标记解析器与第 4.4 的兼容展开；
- `raw`/原文数字只进 `raw_text` 与全文检索，不进入拼音键解析。

---

## 6. 推荐的目标格式规格（v2）

| 项 | 约定 | 依据 |
|---|---|---|
| 格式标识 | `pypinyin-key/2`，记录级 `key_schema` | 区分 v1（默认 TONE3、轻声裸形）与 v2（显式 `5`） |
| 键形状 | TONE3 式：`字母体 + 末尾声调数字`；多 token 用空格或 `-` 连接 | `Style.TONE3=8`（`constants.py:80-81`）；与 `RE_TONE3` 文法一致 |
| 声调值 | `1/2/3/4` 四声；`5` 轻声；不使用 `0`（仅旧读兼容） | `neutral_tone.py:45-47`；`_tone_convert.py:444` |
| 字母表 | 默认小写 ASCII + `v` 代 `ü`；`ê` 可能出现（如 `ê1`）；固定 `v_to_u=False` | 实测 `lv4/lve4/ê1`；`core.py:249-251` |
| token 文法 | `^[a-zê]+(?:[1-5])?$`（默认配置）；开启 `ü` 输出时扩为 `^[a-zêü]+(?:[1-5])?$` | 第 4.1 解析器；纯数字/含多数字/大写一律非拼音 token |
| 轻声产生方式 | 构建期 `neutral_tone_with_five=True`；迁移期按 4.3 决策表 | `core.py:252-254, 379-380` |
| 韵母键 | `Style.FINALS_TONE3` / `to_finals_tone3(..., strict=True)`，同一 flag 与正字约定 | `style/finals.py:31-33`；`_tone_convert.py:270-309` |
| 展示文本 | 继续保存 `Style.TONE` 带调结果；轻声保持裸形，不要把 `5` 渲染成符号 | `docs/usage.rst:41`；`to_tone('shang5')=='shang'` |
| 原文数字 | 与拼音键分字段；`errors='default'` 的透传项标记 `namespace=raw_text` | 第 3 节实测 |
| 旧键兼容 | 读解析器接受 bare（v1 数字命名空间⇒轻声）、TONE2 内嵌形、`0`；查询展开 `x5↔x` | 第 4.4 |
| 配置元数据 | 记录 `strict / v_to_u / neutral_tone_with_five / tone_sandhi / pypinyin 版本` | 这些参数都会改变键字面量 |

验收可用的回归基准直接采用仓库自带参数化用例
（`tests/contrib/test_neutral_tone.py:67-101`），覆盖 `你好 / 男孩儿 /
我们 / 衣裳 / 好吧` 在四种数字风格下的旧值（无 5）与新值（有 5）；
迁移器还应增加本分析中的混合记录用例（裸键+带调恢复、原文数字项、
`0` 旧标、TONE2 旧形）。

---

## 7. 验证记录与参考依据

- 环境：Python 3.12.3，直接以仓库源码导入 `pypinyin 0.55.0`
  （`pypinyin/__init__.py:18`）。
- 测试：`python -m pytest -o addopts=""
  tests/contrib/test_neutral_tone.py tests/contrib/test_tone_convert.py`
  → **214 passed**。
- 行为探针覆盖 16 个代表词 × 9 种风格 × flag 开关、`pinyin()` 嵌套对齐与
  `errors='replace'` 码位行为、30+ 个 token 的跨风格往返、单字库 53,457
  条读音的裸形扫描；参考迁移层（`parse_marker / migrate_token /
  final_key_of / lookup_equivalents`）的全部断言通过，包括盲补反例与
  `ju1→v1` 等音段边界。
- 主要源码依据：
  - 风格枚举与默认值：`pypinyin/constants.py:71-109`
  - 数字风格实现与声调正则：`pypinyin/style/tone.py:16-34`、
    `pypinyin/style/_constants.py:91-96`
  - 轻声 `5` Mixin：`pypinyin/contrib/neutral_tone.py:13-73`
  - 跨风格转换与 `5/0` 处理：`pypinyin/style/_tone_convert.py:75-152,
    270-309, 405-450, 555-568`
  - 标调位置：`pypinyin/style/_tone_rule.py:31-58`
  - 韵母切分与方案还原：`pypinyin/style/_utils.py:33-65`、
    `pypinyin/standard.py:67-161`
  - 顶层参数透传：`pypinyin/core.py:226-282, 329-388`、
    `pypinyin/converter.py:346-373`
  - 官方约定说明：`docs/usage.rst:31-43`
  - 回归用例：`tests/contrib/test_neutral_tone.py:30-101`
  - `5` 规范化历史：`CHANGELOG.rst:101-121`

> 本文件只给出格式结论与迁移/解析规则；未修改仓库代码。分析用的临时验证
> 脚本位于工作区外的 `/tmp/nti/`（`probe.py` 行为探针、`refkey.py` 参考
> 实现与断言），不进入项目仓库。
